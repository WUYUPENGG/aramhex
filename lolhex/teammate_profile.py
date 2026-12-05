"""模块 E2：选人队友名片、本机避坑标签/同队胜负统计、本机 LCU 只读战绩与可选外部摘要协议。

合规与隐私边界（见 AGENTS.md 第 16 条）：
- 仅允许可选的本机 LCU 纯只读 GET 战绩查询（见 lcu_readonly.py），绝不写客户端、不碰 2999/SGP/内存；
- 外部战绩 API 默认关闭（不上传队友 ID），仅当用户显式配置 `ARAMHEX_TEAMMATE_API` 或设置端点时异步查询；
- 本机避坑标签、同队胜负与次数仅持久化在本地 `<app_home>/data/teammates_notes.json`，完全离线。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote

import requests

from . import rank

log = logging.getLogger(__name__)

QUICK_TAGS: tuple[str, ...] = ("避坑", "稳/大腿", "C位", "爱玩软辅", "前排", "需留意")
TAG_KINDS: dict[str, str] = {
    "避坑": "bad",
    "稳/大腿": "good",
    "C位": "accent",
    "爱玩软辅": "accent",
    "前排": "accent",
    "需留意": "warn",
}
SUMMARY_TTL_S = 1800.0  # 外部摘要 30 分钟缓存


def normalize_id(raw_name: str) -> str:
    """统一召唤师 ID 格式（去零宽字符、全角＃转#、去 # 两侧空格）。"""
    return rank.normalize(raw_name or "")


def external_lookup_url(raw_name: str, provider: str = "opgg") -> str:
    """生成一键打开公开战绩网页的链接（不依赖任何登录凭据）。"""
    rid = normalize_id(raw_name)
    if provider == "wegame":
        return "https://www.wegame.com.cn/helper/lol/v2/index.html"
    return f"https://www.op.gg/summoners/search?q={quote(rid, safe='')}"


def derive_tags(
    *,
    win_rate: float | None = None,
    games: int | None = None,
    kda: float | None = None,
    streak: int | None = None,
    role_pref: str | None = None,
) -> list[dict[str, str]]:
    """根据近期大乱斗战绩指标归纳客观、中性的短标签。"""
    tags: list[dict[str, str]] = []
    if isinstance(games, int) and games >= 8 and isinstance(win_rate, (int, float)):
        if win_rate >= 0.58:
            tags.append({"label": "高胜率", "kind": "good"})
        elif win_rate <= 0.38:
            tags.append({"label": "胜率偏低", "kind": "bad"})
        elif win_rate <= 0.44:
            tags.append({"label": "近期偏低", "kind": "warn"})
    if isinstance(streak, int):
        if streak >= 3:
            tags.append({"label": f"{streak}连胜", "kind": "good"})
        elif streak <= -4:
            tags.append({"label": f"{abs(streak)}连败", "kind": "bad"})
        elif streak <= -3:
            tags.append({"label": f"{abs(streak)}连败", "kind": "warn"})
    if isinstance(kda, (int, float)):
        if kda >= 4.0:
            tags.append({"label": "高KDA", "kind": "accent"})
        elif kda <= 1.8 and (games is None or games >= 6):
            tags.append({"label": "低KDA", "kind": "bad"})
    if isinstance(role_pref, str) and role_pref.strip():
        tags.append({"label": role_pref.strip()[:12], "kind": "muted"})
    return tags[:4]


def risk_alert(
    summary: dict | None,
    *,
    local_tag: str | None = None,
    local_note: str = "",
    coop_wins: int = 0,
    coop_losses: int = 0,
) -> dict | None:
    """检测队友避坑标记、近期战绩偏差或本机同队低胜率，生成醒目预警对象（供选人秒退提示）。"""
    reasons: list[str] = []
    severe = False
    is_avoid = local_tag == "避坑"
    if is_avoid:
        severe = True
        note_clean = (local_note or "").strip()
        reasons.append(f"本机避坑({note_clean})" if note_clean else "本机标记避坑")
    coop_games = max(0, int(coop_wins or 0)) + max(0, int(coop_losses or 0))
    if coop_games >= 2:
        coop_wr = int(coop_wins or 0) / coop_games
        if coop_wr <= 0.35:
            if coop_games >= 3 or int(coop_wins or 0) == 0:
                severe = True
            reasons.append(f"同队{int(coop_wins or 0)}胜{int(coop_losses or 0)}负")
    elif is_avoid and coop_games == 1 and int(coop_losses or 0) == 1:
        reasons.append("上局同队负")
    if isinstance(summary, dict):
        games = summary.get("games")
        wr = summary.get("win_rate")
        kda = summary.get("kda")
        streak = summary.get("streak")
        enough_games = games is None or (isinstance(games, int) and games >= 8)
        if isinstance(wr, (int, float)) and enough_games:
            if wr <= 0.38:
                severe = True
                reasons.append(f"近{games}场胜率 {wr * 100:.0f}%" if games else f"胜率 {wr * 100:.0f}%")
            elif wr <= 0.44:
                reasons.append(f"近{games}场胜率 {wr * 100:.0f}%" if games else f"胜率 {wr * 100:.0f}%")
        if isinstance(streak, int) and streak <= -3:
            if streak <= -4:
                severe = True
            reasons.append(f"{abs(streak)}连败")
        if isinstance(kda, (int, float)) and (games is None or (isinstance(games, int) and games >= 6)):
            if kda <= 1.6:
                severe = True
                reasons.append(f"KDA {kda:.1f}")
            elif kda <= 2.0:
                reasons.append(f"KDA {kda:.1f}")
    if local_tag == "需留意":
        reasons.append("本机标记需留意")
    if not reasons:
        return None
    level = "high" if severe else "warn"
    if is_avoid:
        badge = "🚨 避坑重逢"
    elif severe:
        badge = "⚠ 状态低迷"
    elif local_tag == "需留意" and len(reasons) == 1:
        badge = "⚠ 历史需留意"
    else:
        badge = "⚠ 战绩偏低"
    return {
        "level": level,
        "kind": "bad" if severe else "warn",
        "badge": badge,
        "dodge_recommended": bool(severe),
        "reason": " · ".join(reasons),
    }


def team_alerts(mates: list[dict] | None) -> list[dict]:
    """提取当前队列里所有命中避坑/低战绩/连败/需留意预警的队友列表（重度预警排最前）。"""
    alerts: list[dict] = []
    for m in mates or ():
        if not isinstance(m, dict):
            continue
        alert = m.get("alert") or risk_alert(
            m.get("summary"),
            local_tag=m.get("tag"),
            local_note=str(m.get("note") or ""),
            coop_wins=int(m.get("coop_wins") or 0),
            coop_losses=int(m.get("coop_losses") or 0),
        )
        if alert:
            alerts.append({"raw_name": m.get("raw_name") or "", **alert})
    alerts.sort(key=lambda a: (0 if a.get("badge") == "🚨 避坑重逢" else (1 if a.get("level") == "high" else 2)))
    return alerts


def dodge_banner_text(mates: list[dict] | None) -> str:
    """生成选人界面顶部醒目避坑/低胜率预警横幅文案；无预警时返回空串。"""
    alerts = team_alerts(mates)
    if not alerts:
        return ""
    severe = any(a.get("level") == "high" or a.get("dodge_recommended") for a in alerts)
    items = "；".join(f"{a['raw_name']}({a['reason']})" for a in alerts[:2])
    if severe:
        return f"🚨 避坑预警：{items} — 进局前可考虑秒退"
    return f"⚠ 队友战绩留意：{items}"


def normalize_summary(raw_name: str, payload: dict | None) -> dict | None:
    """校验并规整外部战绩 API 返回的 JSON 摘要，屏蔽缺字段或异常类型。"""
    if not isinstance(payload, dict):
        return None
    games = payload.get("games")
    if type(games) is not int or games < 0:
        games = None
    win_rate = payload.get("win_rate", payload.get("winrate"))
    if type(win_rate) not in (int, float) or isinstance(win_rate, bool):
        win_rate = None
    else:
        win_rate = float(win_rate)
        if win_rate > 1.0 and win_rate <= 100.0:
            win_rate /= 100.0
        if not (0.0 <= win_rate <= 1.0):
            win_rate = None
    kda = payload.get("kda")
    if type(kda) not in (int, float) or isinstance(kda, bool) or kda < 0 or kda > 99:
        kda = None
    else:
        kda = round(float(kda), 1)
    streak = payload.get("streak")
    if type(streak) is not int or abs(streak) > 50:
        streak = None
    raw_heroes = payload.get("top_heroes") or payload.get("champions") or ()
    top_heroes: list[str] = []
    if isinstance(raw_heroes, (list, tuple)):
        for h in raw_heroes[:3]:
            if isinstance(h, str) and h.strip():
                top_heroes.append(h.strip()[:16])
            elif isinstance(h, dict) and isinstance(h.get("name"), str) and h["name"].strip():
                top_heroes.append(h["name"].strip()[:16])
    role_pref = payload.get("role_pref")
    role_pref = role_pref.strip()[:12] if isinstance(role_pref, str) and role_pref.strip() else None
    if win_rate is None and games is None and kda is None and not top_heroes and not role_pref:
        return None
    tags = derive_tags(win_rate=win_rate, games=games, kda=kda, streak=streak, role_pref=role_pref)
    return {
        "raw_name": normalize_id(raw_name),
        "games": games,
        "win_rate": round(win_rate, 4) if win_rate is not None else None,
        "kda": kda,
        "streak": streak,
        "top_heroes": top_heroes,
        "role_pref": role_pref,
        "tags": tags,
        "source": str(payload.get("source") or "external_api")[:24],
    }


def summary_brief_text(summary: dict | None) -> str:
    """将结构化战绩摘要压成一行可读短句（供卡片和浮窗共用）。"""
    if not isinstance(summary, dict):
        return ""
    parts: list[str] = []
    games = summary.get("games")
    wr = summary.get("win_rate")
    if wr is not None:
        prefix = f"近{games}场 " if games else "胜率 "
        parts.append(f"{prefix}{wr * 100:.0f}%")
    elif games:
        parts.append(f"近{games}场")
    if summary.get("kda") is not None:
        parts.append(f"KDA {summary['kda']:.1f}")
    heroes = summary.get("top_heroes") or []
    if heroes:
        parts.append("常用: " + "/".join(heroes[:3]))
    return " · ".join(parts)


def configured_endpoint(settings=None) -> str:
    """获取显式配置的外部战绩查询端点；默认空串（关闭，不上传队友 ID）。"""
    env_url = (os.environ.get("ARAMHEX_TEAMMATE_API") or "").strip()
    if env_url:
        return env_url
    if settings is not None:
        val = (getattr(settings, "teammate_api_url", "") or "").strip()
        if val:
            return val
    return ""


def configured_token(settings=None) -> str:
    """获取用户显式保存在本机的可选鉴权 Token（绝不写入代码或日志）。"""
    env_tok = (os.environ.get("ARAMHEX_TEAMMATE_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    if settings is not None:
        val = (getattr(settings, "teammate_api_token", "") or "").strip()
        if val:
            return val
    return ""


def fetch_external_summary(raw_name: str, endpoint: str, *, token: str = "", timeout: float = 4.0) -> dict | None:
    """向用户显式配置的外部接口拉取单个队友战绩摘要；endpoint 为空时直接返回 None。"""
    ep = (endpoint or "").strip()
    rid = normalize_id(raw_name)
    if not ep or not rid:
        return None
    if "{riot_id}" in ep:
        url = ep.replace("{riot_id}", quote(rid, safe=""))
    else:
        sep = "&" if "?" in ep else "?"
        url = f"{ep}{sep}riot_id={quote(rid, safe='')}"
    headers = {"Authorization": f"Bearer {token.strip()}"} if (token or "").strip() else None
    try:
        resp = requests.get(url, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            return None
        return normalize_summary(rid, resp.json())
    except (requests.RequestException, ValueError):
        return None


class TeammateNotebook:
    """本机队友标签、同队次数与可选外部摘要缓存（线程安全，纯离线存储）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._records: dict[str, dict] = {}
        self._summary_cache: dict[str, tuple[float, dict]] = {}
        self._session_id: int | str = 1
        self._session_seen: set[str] = set()
        self._load()

    def _load(self) -> None:
        try:
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._records = {
                        str(k): dict(v)
                        for k, v in raw.items()
                        if isinstance(k, str) and isinstance(v, dict)
                    }
        except (OSError, ValueError):
            self._records = {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._records, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.debug("保存队友备注库失败", exc_info=True)

    @property
    def session_id(self) -> int | str:
        return self._session_id

    def new_session(self, session_id: int | str | None = None) -> int | str:
        """新开一把选人时切换对局 session ID 并重置本局去重集；传入相同 session_id 不清空去重集。"""
        with self._lock:
            if session_id is None:
                nxt = (self._session_id + 1) if isinstance(self._session_id, int) else 1
                self._session_id = nxt
                self._session_seen.clear()
                return self._session_id
            if session_id != self._session_id:
                self._session_id = session_id
                self._session_seen.clear()
            return self._session_id

    def record_seen(self, names: list[str], *, session_id: int | str | None = None) -> None:
        today = date.today().isoformat()
        changed = False
        with self._lock:
            if session_id is not None and session_id != self._session_id:
                self._session_id = session_id
                self._session_seen.clear()
            for raw in names:
                key = normalize_id(raw)
                if not key or key in self._session_seen:
                    continue
                self._session_seen.add(key)
                rec = self._records.setdefault(key, {"met_count": 0, "tag": None, "note": "", "last_seen": today})
                rec["met_count"] = int(rec.get("met_count") or 0) + 1
                rec["last_seen"] = today
                changed = True
            if changed:
                self._save()

    def set_tag(self, raw_name: str, tag: str | None) -> dict:
        key = normalize_id(raw_name)
        if not key:
            return {}
        clean = (tag or "").strip()[:16] or None
        with self._lock:
            rec = self._records.setdefault(key, {"met_count": 1, "tag": None, "note": "", "last_seen": date.today().isoformat()})
            rec["tag"] = clean
            self._save()
            return self.get(key)

    def set_note(self, raw_name: str, note: str) -> dict:
        key = normalize_id(raw_name)
        if not key:
            return {}
        with self._lock:
            rec = self._records.setdefault(key, {"met_count": 1, "tag": None, "note": "", "last_seen": date.today().isoformat()})
            rec["note"] = (note or "").strip()[:60]
            self._save()
            return self.get(key)

    def store_summary(self, raw_name: str, payload: dict | None) -> dict | None:
        key = normalize_id(raw_name)
        norm = normalize_summary(key, payload)
        if not key or norm is None:
            return None
        with self._lock:
            self._summary_cache[key] = (time.monotonic(), norm)
            return dict(norm)

    def get_cached_summary(self, raw_name: str, now: float | None = None) -> dict | None:
        key = normalize_id(raw_name)
        if not key:
            return None
        cur = time.monotonic() if now is None else now
        with self._lock:
            hit = self._summary_cache.get(key)
            if hit and cur - hit[0] <= SUMMARY_TTL_S:
                return dict(hit[1])
        return None

    def record_match_result(self, names: list[str], won: bool) -> int:
        """记录本局与这批队友同队的胜负，累计同队胜率；返回更新的队友数。"""
        today = date.today().isoformat()
        updated = 0
        with self._lock:
            for raw in names or ():
                key = normalize_id(raw)
                if not key:
                    continue
                rec = self._records.setdefault(
                    key,
                    {"met_count": 1, "tag": None, "note": "", "last_seen": today, "wins": 0, "losses": 0},
                )
                if won:
                    rec["wins"] = int(rec.get("wins") or 0) + 1
                    rec["last_result"] = "win"
                else:
                    rec["losses"] = int(rec.get("losses") or 0) + 1
                    rec["last_result"] = "loss"
                rec["last_seen"] = today
                updated += 1
            if updated:
                self._save()
        return updated

    def get(self, raw_name: str) -> dict:
        key = normalize_id(raw_name)
        with self._lock:
            rec = self._records.get(key) or {}
            summary = self.get_cached_summary(key)
            tag = rec.get("tag")
            wins = int(rec.get("wins") or 0)
            losses = int(rec.get("losses") or 0)
            coop_games = wins + losses
            return {
                "tag": tag,
                "tag_kind": TAG_KINDS.get(tag, "muted") if tag else None,
                "note": rec.get("note") or "",
                "met_count": int(rec.get("met_count") or 0),
                "coop_wins": wins,
                "coop_losses": losses,
                "coop_win_rate": round(wins / coop_games, 4) if coop_games else None,
                "last_result": rec.get("last_result"),
                "last_seen": rec.get("last_seen"),
                "lookup_url": external_lookup_url(key),
                "summary": summary,
            }

    def enrich(self, mates: list[dict]) -> list[dict]:
        """将本机避坑标签、同队胜负与次数、一键查战绩链接与已缓存/LCU 摘要合并进队友条目。"""
        out: list[dict] = []
        for m in mates or ():
            if not isinstance(m, dict):
                continue
            raw = m.get("raw_name") or ""
            info = self.get(raw) if raw else {}
            # 外部/LCU 摘要已存在时优先用其值；保留条目自身已传入的 summary/tag 以便测试注入
            merged_summary = m.get("summary") or info.get("summary")
            merged_tag = m.get("tag") if m.get("tag") is not None else info.get("tag")
            merged_note = m.get("note") if m.get("note") is not None else info.get("note", "")
            cw = max(int(m.get("coop_wins") or 0), int(info.get("coop_wins") or 0))
            cl = max(int(m.get("coop_losses") or 0), int(info.get("coop_losses") or 0))
            cg = cw + cl
            alert = m.get("alert") or risk_alert(
                merged_summary,
                local_tag=merged_tag,
                local_note=str(merged_note or ""),
                coop_wins=cw,
                coop_losses=cl,
            )
            out.append({
                **m,
                "tag": merged_tag,
                "tag_kind": TAG_KINDS.get(merged_tag, "muted") if merged_tag else info.get("tag_kind"),
                "note": merged_note,
                "met_count": max(int(m.get("met_count") or 0), int(info.get("met_count") or 0)),
                "coop_wins": cw,
                "coop_losses": cl,
                "coop_win_rate": round(cw / cg, 4) if cg else None,
                "last_result": m.get("last_result") or info.get("last_result"),
                "lookup_url": m.get("lookup_url") or info.get("lookup_url") or external_lookup_url(raw),
                "summary": merged_summary,
                "summary_text": summary_brief_text(merged_summary),
                "alert": alert,
            })
        return out
