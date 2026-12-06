"""本机只读 Live Client Data API（127.0.0.1:2999）客户端。

合规护栏：
1. 仅允许向本机 `https://127.0.0.1:2999` 发送纯只读 HTTP `GET` 请求，绝不写内存、不注入、不模拟操作；
2. 路径硬编码白名单（仅 Riot 官方公开文档化的 2 条只读接口）：
   - GET /liveclientdata/activeplayer
   - GET /liveclientdata/playerlist
3. 强制 `trust_env=False`（直连本机，不走系统代理），短超时（0.6s）+ 失败退避，绝不阻塞主线程；
4. 可在设置中一键关闭（`settings.live_client_readonly`）。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import requests
import urllib3

log = logging.getLogger(__name__)

ALLOWED_LIVE_PATHS: frozenset[str] = frozenset({
    "/liveclientdata/activeplayer",
    "/liveclientdata/playerlist",
})


class LiveClientReadOnlyError(ValueError):
    """试图访问白名单之外的 2999 路径时抛出。"""


def assert_live_readonly_path(path: str) -> str:
    clean = "/" + (path or "").strip().lstrip("/")
    if clean not in ALLOWED_LIVE_PATHS:
        raise LiveClientReadOnlyError(f"拒绝访问非白名单 2999 路径：{clean}")
    return clean


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def normalize_crit_chance(raw_val: Any) -> float:
    """将 Riot 2999 返回的 critChance 统一归一化为 0.0–2.0 比例（兼容 0..1 与 0..100 口径）。"""
    v = max(0.0, _to_float(raw_val, 0.0))
    if v > 1.5:
        v /= 100.0
    return round(v, 4)


def parse_active_player(payload: Any) -> dict | None:
    """解析 `/liveclientdata/activeplayer` → 标准化实时面板属性字典。"""
    if not isinstance(payload, dict):
        return None
    stats = payload.get("championStats")
    if not isinstance(stats, dict):
        return None
    riot_id = str(
        payload.get("riotId")
        or (
            f"{payload.get('riotIdGameName')}#{payload.get('riotIdTagLine')}"
            if payload.get("riotIdGameName") and payload.get("riotIdTagLine")
            else payload.get("summonerName") or ""
        )
    ).strip()
    return {
        "riot_id": riot_id,
        "summoner_name": str(payload.get("summonerName") or "").strip(),
        "level": int(_to_float(payload.get("level"), 1)),
        "current_gold": round(_to_float(payload.get("currentGold"), 0.0), 1),
        "attack_damage": round(_to_float(stats.get("attackDamage"), 0.0), 1),
        "ability_power": round(_to_float(stats.get("abilityPower"), 0.0), 1),
        "attack_speed": round(_to_float(stats.get("attackSpeed"), 0.0), 3),
        "crit_chance": normalize_crit_chance(stats.get("critChance")),
        "crit_damage": round(_to_float(stats.get("critDamage"), 175.0), 1),
        "ability_haste": round(_to_float(stats.get("abilityHaste"), 0.0), 1),
        "max_health": round(_to_float(stats.get("maxHealth"), 0.0), 1),
        "armor": round(_to_float(stats.get("armor"), 0.0), 1),
        "magic_resist": round(_to_float(stats.get("magicResist"), 0.0), 1),
        "armor_pen_flat": round(_to_float(stats.get("physicalLethality"), 0.0), 1),
        "armor_pen_pct": round(_to_float(stats.get("armorPenetrationPercent"), 0.0), 3),
        "magic_pen_flat": round(_to_float(stats.get("magicPenetrationFlat"), 0.0), 1),
        "magic_pen_pct": round(_to_float(stats.get("magicPenetrationPercent"), 0.0), 3),
        "life_steal": round(_to_float(stats.get("lifeSteal"), 0.0), 3),
        "omnivamp": round(_to_float(stats.get("omnivamp"), 0.0), 3),
        "source": "live_client_2999",
    }


def _player_match_keys(player: dict) -> set[str]:
    keys: set[str] = set()
    for field in ("riotId", "summonerName"):
        v = str(player.get(field) or "").strip().lower()
        if v:
            keys.add(v)
    gn = str(player.get("riotIdGameName") or "").strip()
    tl = str(player.get("riotIdTagLine") or "").strip()
    if gn and tl:
        keys.add(f"{gn}#{tl}".lower())
    if gn:
        keys.add(gn.lower())
    return keys


def _extract_item_ids(player: dict) -> list[str]:
    out: list[str] = []
    for it in player.get("items") or ():
        if not isinstance(it, dict):
            continue
        iid = it.get("itemID")
        if iid is None:
            continue
        try:
            iid_int = int(iid)
        except (TypeError, ValueError):
            continue
        # 跳过饰品/眼（3340/3363/3364/2052 魄罗佳肴）与无效 ID
        if iid_int <= 0 or iid_int in (2052, 3340, 3363, 3364):
            continue
        out.append(str(iid_int))
    return out


def parse_player_list(
    payload: Any,
    *,
    active_riot_id: str = "",
    active_summoner_name: str = "",
) -> dict | None:
    """解析 `/liveclientdata/playerlist` → 本人精确装备列表与敌方实时摘要。"""
    if not isinstance(payload, list) or not payload:
        return None
    want_keys = {
        k.strip().lower()
        for k in (
            active_riot_id,
            active_summoner_name,
            active_riot_id.split("#", 1)[0] if "#" in active_riot_id else "",
        )
        if k and k.strip()
    }
    me: dict | None = None
    for p in payload:
        if not isinstance(p, dict):
            continue
        if want_keys and (_player_match_keys(p) & want_keys):
            me = p
            break
    if me is None:
        return None
    my_team = str(me.get("team") or "").upper()
    my_items = _extract_item_ids(me)
    enemies: list[dict] = []
    allies: list[dict] = []
    for p in payload:
        if not isinstance(p, dict):
            continue
        team = str(p.get("team") or "").upper()
        scores = p.get("scores") if isinstance(p.get("scores"), dict) else {}
        row = {
            "champion_name": str(p.get("championName") or "").strip(),
            "raw_champion_name": str(p.get("rawChampionName") or "").strip(),
            "items": _extract_item_ids(p),
            "kills": int(_to_float(scores.get("kills"), 0)),
            "deaths": int(_to_float(scores.get("deaths"), 0)),
            "assists": int(_to_float(scores.get("assists"), 0)),
            "level": int(_to_float(p.get("level"), 1)),
            "is_dead": bool(p.get("isDead")),
        }
        if my_team and team and team != my_team:
            enemies.append(row)
        else:
            allies.append(row)
    return {
        "my_champion_name": str(me.get("championName") or "").strip(),
        "my_team": my_team,
        "owned_items": my_items,
        "allies": allies,
        "enemies": enemies,
        "source": "live_client_2999",
    }


class LiveClientReader:
    """本机 127.0.0.1:2999 严格只读 GET 客户端（短超时 + 失败退避）。"""

    BASE_URL = "https://127.0.0.1:2999"

    def __init__(self, *, timeout: float = 0.6, fail_backoff_s: float = 2.5):
        self.timeout = float(timeout)
        self.fail_backoff_s = float(fail_backoff_s)
        self._lock = threading.RLock()
        self._session = requests.Session()
        self._session.trust_env = False  # 直连本机 127.0.0.1，绝不走代理
        self._last_fail_at = 0.0
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def get_json(self, path: str) -> tuple[int, Any]:
        clean = assert_live_readonly_path(path)
        now = time.monotonic()
        with self._lock:
            if now - self._last_fail_at < self.fail_backoff_s:
                return 0, None
        try:
            resp = self._session.get(
                f"{self.BASE_URL}{clean}",
                timeout=self.timeout,
                verify=False,
            )
        except requests.RequestException:
            with self._lock:
                self._last_fail_at = time.monotonic()
            return 0, None
        if resp.status_code != 200:
            if resp.status_code >= 500 or resp.status_code == 404:
                with self._lock:
                    self._last_fail_at = time.monotonic()
            return resp.status_code, None
        try:
            return 200, resp.json()
        except ValueError:
            return 200, None

    def fetch_snapshot(self) -> dict | None:
        """一次性读取当前对局本人实时属性与精确已购装备；不在对局或未开启时返回 None。"""
        st1, active_raw = self.get_json("/liveclientdata/activeplayer")
        if st1 != 200:
            return None
        active = parse_active_player(active_raw)
        if active is None:
            return None
        st2, players_raw = self.get_json("/liveclientdata/playerlist")
        plist = (
            parse_player_list(
                players_raw,
                active_riot_id=active["riot_id"],
                active_summoner_name=active["summoner_name"],
            )
            if st2 == 200
            else None
        )
        return {
            **active,
            "owned_items": list((plist or {}).get("owned_items") or ()),
            "my_champion_name": (plist or {}).get("my_champion_name") or "",
            "live_enemies": list((plist or {}).get("enemies") or ()),
            "live_allies": list((plist or {}).get("allies") or ()),
            "fetched_at": time.monotonic(),
        }
