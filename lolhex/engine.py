"""核心调度：英雄识别、海克斯识别与推荐。**不接入 LCU**。

线程：
- data：启动时及定期刷新数据（腾讯官方资料；统计数据有新版本时下载）；
- observer：只看窗口是否存在——客户端在前台且游戏没开时，截图识别选英雄界面：
  头像比对认出预选栏和我方的英雄（标胜率），OCR 认出自己的英雄名；
- vision：游戏窗口在前台时截屏识别海克斯三选一。
浮窗只读 snapshot()，并通过 set_hero / rescan / reset_calibration 操作。
"""

from __future__ import annotations

import copy
import json
from contextlib import nullcontext, contextmanager
import logging
import random
import threading
import time
from pathlib import Path

from . import cloud, i18n, item_rules, lcu_readonly, live_client, live_stats_advisor, recommend, team_comp, teammate_profile
from .config import Settings, app_home
from .data.public import PublicStore
from .data.store import DataStore
from .panel import hero_panel
from .vision import window as win
from .vision.matcher import NameMatcher, normalize
from .vision.protocol import EnemyRosterState, InventoryTracker, empty_inventory_state

log = logging.getLogger(__name__)
# 没在选海克斯时标题条多久读一次，按这台电脑每次认字实际花的 CPU 时间自动定（1.1.7 起代替设置页的「识别频率」）：
# 间隔 = 认字 CPU 时间 × auto_idle_factor（默认 5，云控可调，0 关掉），即空闲时识别线程最多占一个核的 1/5；
# 不低于 scan_interval_ms，不超过 AUTO_IDLE_MAX_MS。出现海克斯后照旧按 scan_interval_ms 快扫。
# 9800X3D 实测每次约 51 毫秒 → 约 0.3 秒，和以前一样；慢 3 倍的电脑约 0.75 秒。
AUTO_IDLE_MAX_MS = 1200
PRIORITY_CN = {"normal": "正常", "below_normal": "低于正常", "lowest": "最低一档"}
TEAMMATE_BACKOFF_BASE_S = 15.0
TEAMMATE_BACKOFF_MAX_S = 300.0


_AUG_ALIASES: dict[str, list[str]] | None = None


def augment_aliases() -> dict[str, list[str]]:
    """{海克斯 ID: [OCR 常读错的写法]}，随安装包带（lolhex/data/augment_aliases.json）。"""
    global _AUG_ALIASES
    if _AUG_ALIASES is None:
        try:
            d = json.loads(Path(__file__).with_name("data").joinpath("augment_aliases.json").read_text(encoding="utf-8"))
            _AUG_ALIASES = {str(k): [str(x) for x in v] for k, v in d["aliases"].items() if isinstance(v, list)}
        except (OSError, ValueError, KeyError, AttributeError):
            _AUG_ALIASES = {}
    return {**_AUG_ALIASES, **cloud.get()["augments"]["aliases"]}


def augment_matcher(store, settings) -> NameMatcher:
    """三选一认字用的名字表：中文用腾讯的名字，再加繁中（台服等）和马来西亚服简中的名字；外服用那种语言的名字（ID 一样）。
    外服名字表里没有的（刚上线、名字表还没更新），退回中文名。"""
    names: dict[str, str | list[str]] = {aid: a["name"] for aid, a in store.mayhem_augments().items()}
    foreign = i18n.augment_names(settings.game_lang)
    if foreign:
        names = {aid: foreign.get(aid) or n for aid, n in names.items()}
        names.update({aid: n for aid, n in foreign.items() if aid not in names})
    else:
        extra = i18n.chinese_extra_augment_names()
        names = {aid: [n] + [x for x in extra.get(aid, []) if x != n] if extra.get(aid) else n
                 for aid, n in names.items()}
        # 腾讯资料还没有的（测试服新海克斯）：用拳头的简中、繁中名认，统计数据有了再显示胜率
        from .recommend import HIDDEN_AUGMENTS
        listed = getattr(store, "augments", None)  # 完整的腾讯资料（含别的模式）；拿不到就不补，免得把整张表当新海克斯
        if listed:
            unlisted = i18n.unlisted_augment_names(set(listed) | set(names))
            names.update({aid: n for aid, n in unlisted.items() if aid not in HIDDEN_AUGMENTS})
    # OCR 常读错的写法（augment_aliases.json）：同一个 ID 多一个名字，和繁中名一样
    for aid, extra in augment_aliases().items():
        if aid in names:
            n = names[aid]
            names[aid] = (n if isinstance(n, list) else [n]) + extra
    return NameMatcher(names, settings.match_threshold, min_margin=6.0,
                       trad=None if foreign else i18n.trad_chars(), trad_skip=i18n.trad_skip())


def pick_my_hero(found: list[tuple[str, float, int]]) -> tuple[str | None, list[str]]:
    """选英雄界面 OCR 到的英雄名 → (本人英雄, 候选)。
    found: [(heroId, 匹配分, 文字高度)]。界面上自己的英雄名字号最大；
    最大字号明显大于其他（≥1.3 倍）才自动认定，否则只给候选让玩家点选。"""
    best: dict[str, tuple[float, int]] = {}
    for hid, sc, h in found:
        if hid not in best or h > best[hid][1]:
            best[hid] = (sc, h)
    order = sorted(best, key=lambda k: (-best[k][1], -best[k][0]))
    if not order:
        return None, []
    if len(order) == 1 or best[order[0]][1] >= 1.3 * best[order[1]][1]:
        return order[0], order[:6]
    return None, order[:6]


# 国服胜率排名 → 评级：前 10% S，30% A，60% B，85% C，其余 D
GRADES = ((0.10, "S"), (0.30, "A"), (0.60, "B"), (0.85, "C"), (1.01, "D"))


def rank_grade(rank, total) -> str | None:
    if not rank or not total:
        return None
    q = rank / total
    return next(g for lim, g in GRADES if q <= lim)


def _unread(offer: dict, i: int) -> str:
    """日志里没认出的卡：带上 OCR 读到的原文（截短），方便查是哪个海克斯名对不上。"""
    texts = offer.get("texts") or []
    text = " ".join(str(texts[i]).split())[:16] if i < len(texts) and texts[i] else ""
    return f"未识别「{text}」" if text else "未识别"


class Engine:
    def __init__(self, settings: Settings, home: Path | None = None, store: DataStore | None = None):
        self.settings = settings
        self.home = home or app_home()
        if store is not None:
            self.store = store
        else:
            self.store = PublicStore(self.home / "data", settings.refresh_hours,
                                     check_updates=settings.check_data_updates, managed_official=True)
        if hasattr(self.store, "set_band"):
            self.store.set_band(settings.data_band or None)
        self._lock = threading.RLock()
        if getattr(self.store, "official", None) is not None:
            @contextmanager
            def activation_guard():
                # 与阶段切换共用锁；不能在检查 hold 后、写入完成前进入游戏。
                with self._lock, self.store._lock:
                    yield
            self.store.official.activation_guard = activation_guard
            self.store.activation_guard = activation_guard
        self._stop = threading.Event()
        self._data_wake = threading.Event()  # 对局结束时叫醒数据线程：对局中推迟的数据更新马上补上
        if hasattr(self.store, "hold"):
            self.store.hold = lambda: (self.state["phase"] == "ingame"
                                       or bool(self.state.get("champ_select")))
        self._rescan = threading.Event()
        self._detector = None  # 延迟创建，避免没进游戏就加载 OCR 模型
        self._icon_bank = None  # 英雄头像库，头像下载好后创建
        self._item_bank = None  # 装备图标库（模块 B，离线从 item_icons.json 后台预热）
        self._item_bank_lock = threading.Lock()
        self._teammate_tracker = None  # 选人聊天框队友 ID 多帧缓存（模块 E1）
        self._teammate_notebook = teammate_profile.TeammateNotebook(self.home / "data" / "teammates_notes.json")
        self._match_session_id = 1
        self._teammate_fetching: set[str] = set()
        self._teammate_failures: dict[str, dict] = {}
        self._loading_tracker = None   # 加载界面敌方 5 人追踪器（模块 C）
        self._scoreboard_tracker = None  # 局内 Tab 记分板跨帧增量追踪器（模块 C2）
        self._inventory_tracker = InventoryTracker()  # 底部 6 格已购装备独立追踪器（与商店开关解耦）
        self._enemy_roster = EnemyRosterState()  # 敌方 5 槽位来源优先级状态机（手动 > 加载页 > 记分板）
        self._shop_memo = None         # 局内商店格子静止缓存（模块 B）
        self._shop_anchor_fp = None    # 已开商店顶栏缩略指纹（30ms 极速关店探针，杜绝冰面/HDR 误判残影）
        self._shop_grid_fp = None      # 已开商店网格微缩略指纹（30ms 滚动/切页即时重扫，消除拖滚偏移）
        self._shop_listeners: list = []  # 商店开/关事件直推监听（砍掉 90ms UI 定时轮询残影）
        self._last_aux_scan = 0.0
        from .data.icons import IconCache
        self.icons = IconCache(self.home / "data" / "img", allow_network=False)
        self._cs_memo = None    # 选人界面各位置的识别结果缓存（champselect.Memo）
        self._manual_hero = False
        self._cs_last_seen = 0.0  # 上次在选英雄界面里的时刻（time.monotonic）
        self._cs_gone_since = None  # 扫描确认离开选英雄界面的时刻；客户端不在前台（没扫描）不算离开
        self._last_eval_log = None  # 同一个三选一只记一次评估结果
        self._evaluation_revision = 0
        self._panel_cache: tuple[str | None, dict | None] = (None, None)
        self.state: dict = {
            "phase": None,  # None / client / ingame
            "hero_id": None, "hero_source": None, "hero_candidates": [],
            "game_window": False, "client_window": False,
            "vision": {"status": "idle", "calibrated": False, "last_scan": None, "blank": False},
            "offer": None, "evaluation": None,
            "champ_select": None,  # {"bench": [...], "team": [...], "teammates"?: [...]}，每项带胜率和排名
            "match_teammates": [], # 本局队友列表（跨选人→局内保留，供局内一键标记避坑/记本局胜负）
            "last_match_teammates": [],  # 赛后大厅保留的上局队友列表（供对局结束后一键拉黑/避坑与记胜负）
            "self_stats": None,    # 本机只读 LCU 读取的当前账号近期大乱斗胜率摘要
            "allies": [],          # 加载页/记分板识别的我方 5 人 ID（供阶段一开局双边阵容分析）
            "enemies": None,       # 模块 C/C2：敌方 5 人、定位画像、开局双边分析与记分板动态威胁
            "scoreboard": None,    # 模块 C2：Tab 记分板跨帧聚合快照（双方头像/装备/敌方 KDA）
            "inventory": empty_inventory_state(),  # 模块 B：底部 6 格已购装备持久化状态（关店不丢失）
            "shop": None,          # 模块 B：商店打开时的装备框选状态
            "build_route_index": 0,  # 当前选中的核心三件出装路线索引（0=默认推荐，1/2=胜率备选路线）
            "build_route_items": None,  # 玩家在浮窗点击某条路线时的精确 3 件装备 ID，确保所见即所框
            "picked_augments": [], # 模块 D：本局已选海克斯 ID 列表（三选一关闭时自动按点击位置记录，也支持浮窗一键校正与 Tab 双重巩固）
            "last_offer_slots": [], # 最近一组出现过的三选一海克斯 ID（供浮窗快捷校正/补录）
            "offer_history": [],    # 本局每轮三选一出现过的完整候选池（供 Tab 3×2 图标双重巩固精准消歧）
            "skipped_items": [],   # 本局玩家在浮窗手动「跳过」的装备 ID 列表（新开局自动清空）
            "shop_recommend_paused": False,  # 本局玩家手动点击「取消推荐」时暂停商店打框（新开局自动恢复）
            "global_shield_encounter": False,  # 本局存在全局护盾奇遇/海克斯（如死亡蜡烛全队护盾）时手动一键激活破盾优先
            "live_stats": None,    # 本机 127.0.0.1:2999 纯只读实时面板属性/暴击/金币/已购装备
            "stat_advice": None,   # 基于实时面板计算的 750g 属性锻造优先级与暴击溢出预警
            "build_feedback_events": [],  # 本地脱敏出装反馈事件缓冲（供后续 opt-in 上报优化统计）
        }

    # ---------- 生命周期 ----------

    def start(self) -> None:
        for name, fn in (("data", self._data_loop), ("observer", self._observer_loop),
                         ("vision", self._vision_loop), ("shop", self._shop_loop),
                         ("shop_watchdog", self._shop_close_watchdog),
                         ("item_bank", self._prewarm_item_bank),
                         ("ocr_warmup", self._prewarm_ocr)):
            threading.Thread(target=fn, name=name, daemon=True).start()

    def _prewarm_item_bank(self) -> None:
        """后台预热离线装备图标向量库，消除对局中首次按 P 打开商店时的 300–500ms 冷启动。"""
        if self._stop.wait(0.25):
            return
        if not getattr(self.settings, "shop_overlay", True):
            return
        try:
            self._ensure_item_bank()
        except Exception:
            log.debug("装备图标库预热跳过", exc_info=True)

    def _prewarm_ocr(self) -> None:
        """后台低优先级预热本地 ONNX OCR 会话，消灭进局首次选海克斯 1.5–4 秒冷启动（低配省电模式下跳过）。"""
        if self._stop.wait(1.0):
            return
        if getattr(self.settings, "low_power_mode", False):
            return
        try:
            win.set_vision_thread("lowest", True, False)
        except Exception:
            pass
        try:
            import numpy as np
            from .vision.ocr import OCR
            OCR.get().recognize(np.zeros((32, 64, 3), np.uint8))
            log.debug("OCR 后台预热完成")
        except Exception:
            log.debug("OCR 后台预热跳过", exc_info=True)

    def stop(self) -> None:
        self._stop.set()
        self._data_wake.set()

    def cloud_changed(self) -> None:
        """收到云控后让后台重算资料到期时间，不能继续等待旧的长间隔。"""
        self._data_wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            s = copy.deepcopy(self.state)
        s["data"] = self.store.status()
        st = self.settings
        s["settings"] = {
            "show_winrate": getattr(st, "show_winrate", True),
            "badge_position": getattr(st, "badge_position", "top"),
            "overlay_on_demand": getattr(st, "overlay_on_demand", True),
            "overlay_pin_button": getattr(st, "overlay_pin_button", True),
            "overlay_pin_panel": getattr(st, "overlay_pin_panel", True),
            "game_lang": getattr(st, "game_lang", "zh_CN"),
            "theme_mode": getattr(st, "theme_mode", "system"),
            "ui_preset": getattr(st, "ui_preset", "liquid"),
            "frame_style": getattr(st, "frame_style", "prismatic"),
            "low_power_mode": getattr(st, "low_power_mode", False),
            "shop_overlay": getattr(st, "shop_overlay", True),
            "enemy_rules": getattr(st, "enemy_rules", True),
            "teammate_ocr": getattr(st, "teammate_ocr", True),
            "lcu_readonly_history": getattr(st, "lcu_readonly_history", True),
            "lcu_client_dir": getattr(st, "lcu_client_dir", ""),
            "teammate_api_configured": bool(teammate_profile.configured_endpoint(st)),
            "overlay_opacity": getattr(st, "overlay_opacity", 85),
            "overlay_scale": getattr(st, "overlay_scale", 1.0),
        }
        s["hero"] = self.store.heroes.get(s["hero_id"] or "")
        s["candidates"] = [self.store.heroes.get(h, {"id": h}) for h in s["hero_candidates"]]
        s["hero_patch_note"] = (
            self.store.hero_patch_note(s["hero_id"])
            if s.get("hero_id") and hasattr(self.store, "hero_patch_note")
            else None
        )
        s["patch_notes_meta"] = self.store.patch_notes_meta() if hasattr(self.store, "patch_notes_meta") else {}
        return s

    def add_shop_listener(self, fn) -> None:
        """注册商店开/关状态变化监听（在状态变更后立即触发，供 UI 毫秒级隐藏关店框选）。"""
        listeners = getattr(self, "_shop_listeners", None)
        if listeners is None:
            listeners = []
            self._shop_listeners = listeners
        if callable(fn) and fn not in listeners:
            listeners.append(fn)

    def _set(self, **kw) -> None:
        shop_changed: bool | None = None
        with self._lock:
            if "shop" in kw:
                was_open = bool((self.state.get("shop") or {}).get("open"))
                now_open = bool((kw["shop"] or {}).get("open")) if isinstance(kw["shop"], dict) else False
                if was_open != now_open:
                    shop_changed = now_open
            self.state.update(kw)
        if shop_changed is not None:
            for fn in list(getattr(self, "_shop_listeners", None) or ()):
                try:
                    fn(shop_changed)
                except Exception:
                    log.debug("商店状态监听回调异常", exc_info=True)

    # ---------- 玩家操作 ----------

    def set_hero(self, hero_key) -> None:
        hid = self.store.resolve_hero(hero_key) if hero_key else None
        self._manual_hero = hid is not None
        prev_hid = self.state.get("hero_id")
        if hid != prev_hid:
            self._set(
                hero_id=hid,
                hero_source="manual" if hid else None,
                hero_candidates=[],
                build_route_index=0,
                build_route_items=None,
                skipped_items=[],
                shop_recommend_paused=False,
            )
        else:
            self._set(hero_id=hid, hero_source="manual" if hid else None, hero_candidates=[])
        if hid:
            threading.Thread(target=self._prefetch_hero, args=(hid,), daemon=True).start()
        self._reevaluate()

    def set_build_route(self, index: int, items: list[str] | tuple[str, ...] | None = None) -> int:
        """切换局内商店框选跟随的核心出装路线（传入 items 时严格按浮窗展示的那 3 件装备打框）。"""
        try:
            idx = max(0, int(index))
        except (TypeError, ValueError):
            idx = 0
        clean_items = [str(x).strip() for x in (items or ()) if str(x).strip()][:3] or None
        hid = self.state.get("hero_id")
        if clean_items is None and hid and hasattr(self.store, "shop_item_stats"):
            try:
                stats = self.store.shop_item_stats(hid, route_index=idx)
            except TypeError:
                stats = self.store.shop_item_stats(hid)
            if isinstance(stats, dict):
                idx = int(stats.get("active_route_index") or 0)
        self._set(build_route_index=idx, build_route_items=clean_items)
        log.info("出装路线切换：路线 %d（%s）", idx + 1, " → ".join(clean_items) if clean_items else "默认统计")
        return idx

    def set_band(self, band: str | None, by_user: bool = True) -> None:
        """切换参考分数段（None/"" = 全体），记住选择，并按新数据重算面板和三选一推荐。
        by_user=False：云控改的，不算玩家自己选的。"""
        if by_user:
            self.settings.set_by_user("data_band", band or "")  # 云控正在强制时只记下玩家要的值
        else:
            self.settings.data_band = band or ""
        band = self.settings.data_band or None
        self.settings.save()
        if hasattr(self.store, "set_band"):
            self.store.set_band(band or None)
        self._panel_cache = (None, None)
        hid = self.state.get("hero_id")
        if hid:
            threading.Thread(target=self._prefetch_hero, args=(hid,), daemon=True).start()
        self._reevaluate()

    def correct_slot(self, index: int, augment_id: str | None) -> None:
        with self._lock:
            offer = self.state.get("offer")
            if not offer or not 0 <= index < len(offer["slots"]):
                return
            offer["slots"][index] = augment_id
            offer["corrected"] = True
        self._reevaluate()

    def rescan(self) -> None:
        with self._lock:
            self._scan_epoch = getattr(self, "_scan_epoch", 0) + 1
        if self._detector:
            self._detector._last_fp = None
        self._rescan.set()

    def set_game_lang(self, lang: str) -> None:
        """设置里换了游戏语言：换认字用的名字表，选人界面的缓存作废。"""
        self.settings.game_lang = i18n.normalize_lang(lang)
        self._hm = None
        self._cs_memo = None
        if self._detector:
            self._detector.set_matcher(self._augment_matcher())
        self.rescan()
        log.info("游戏语言：%s", self.settings.game_lang)

    def reset_calibration(self) -> None:
        with self._lock:
            self._scan_epoch = getattr(self, "_scan_epoch", 0) + 1
        if self._detector:
            self._detector.reset_calibration()
        self.state["vision"]["calibrated"] = False
        self._rescan.set()

    def _inventory_tracker_obj(self) -> InventoryTracker:
        tr = getattr(self, "_inventory_tracker", None)
        if tr is None:
            tr = InventoryTracker()
            self._inventory_tracker = tr
        return tr

    def _enemy_roster_obj(self) -> EnemyRosterState:
        roster = getattr(self, "_enemy_roster", None)
        if roster is None:
            roster = EnemyRosterState()
            self._enemy_roster = roster
        return roster

    def _known_ally_ids(self, scoreboard: dict | None = None) -> list[str]:
        """汇总已知我方英雄 ID（加载页 > Tab 记分板 > 选人队列 > 当前自选英雄，去重最多 5 人）。"""
        out: list[str] = []
        seen: set[str] = set()
        sources = [
            self.state.get("allies") or (),
            (scoreboard or self.state.get("scoreboard") or {}).get("ally_ids") or (),
            [s.get("hero_id") for s in ((self.state.get("champ_select") or {}).get("team") or ()) if isinstance(s, dict)],
            [self.state.get("hero_id")] if self.state.get("hero_id") else (),
        ]
        for seq in sources:
            for raw in seq:
                if not raw:
                    continue
                hid = str(raw)
                if hid not in seen:
                    seen.add(hid)
                    out.append(hid)
                    if len(out) >= 5:
                        return out
        return out

    def set_enemies(
        self,
        hero_ids: list[str] | None,
        source: str = "manual",
        *,
        scoreboard: dict | None = None,
        slot_entries: list[dict] | None = None,
        require_scoreboard_confirm: bool = False,
    ) -> dict | None:
        """按来源优先级（手动 > 加载页 > 记分板）设置/合并敌方阵容，触发规则式出装与阶段一双边分析重算。"""
        roster = self._enemy_roster_obj()
        with getattr(self.store, "_lock", nullcontext()):
            if source == "manual":
                resolved: list[str] = []
                for raw in hero_ids or ():
                    if not raw:
                        continue
                    hid = self.store.resolve_hero(raw) if hasattr(self.store, "resolve_hero") else str(raw)
                    if hid:
                        resolved.append(str(hid))
                entries = roster.apply_manual(resolved)
                allowed = True
            else:
                raw_entries: list[dict] = []
                if slot_entries is not None:
                    for idx, item in enumerate(slot_entries):
                        if not isinstance(item, dict) or not item.get("hero_id"):
                            continue
                        hid = self.store.resolve_hero(item["hero_id"]) if hasattr(self.store, "resolve_hero") else str(item["hero_id"])
                        if not hid:
                            continue
                        raw_entries.append({
                            **item,
                            "slot": int(item.get("slot", idx)),
                            "hero_id": str(hid),
                        })
                else:
                    for idx, raw in enumerate(hero_ids or ()):
                        if not raw:
                            continue
                        hid = self.store.resolve_hero(raw) if hasattr(self.store, "resolve_hero") else str(raw)
                        if not hid:
                            continue
                        raw_entries.append({
                            "slot": idx,
                            "hero_id": str(hid),
                            "confidence": 0.9,
                            "source": source,
                        })
                entries, allowed = roster.merge_entries(
                    raw_entries,
                    source=source,
                    require_scoreboard_confirm=require_scoreboard_confirm,
                )

            if not entries:
                profile = None
            elif not allowed and scoreboard is None:
                return self.state.get("enemies")
            else:
                sb_obj = scoreboard if scoreboard is not None else self.state.get("scoreboard")
                primary_src = roster.primary_source() or source
                profile = item_rules.enemy_profile(
                    self.store,
                    [e["hero_id"] for e in entries],
                    source=primary_src,
                    scoreboard=sb_obj,
                    slot_entries=entries,
                    confirmed=True,
                )
                if profile is not None:
                    ally_ids = self._known_ally_ids(scoreboard=sb_obj)
                    opening = item_rules.analyze_matchup_opening(
                        self.store,
                        ally_ids,
                        [e["hero_id"] for e in entries],
                        enemies_profile=profile,
                        scoreboard=sb_obj,
                    )
                    if opening is not None:
                        profile["opening_analysis"] = opening
        with self._lock:
            if source == "manual" or profile is not None:
                self.state["enemies"] = profile
                self._panel_cache = (None, None)
        return self.state.get("enemies")

    def _ensure_hero_bank(self):
        """确保离线英雄头像库就绪（同时合入腾讯头像与拳头客户端新版头像，对局中直接启动也可识别 Tab 记分板）。"""
        if getattr(self, "_icon_bank", None) is not None:
            return self._icon_bank
        from .vision import portraits
        import cv2
        import numpy as np

        heroes = getattr(self.store, "heroes", None) or {}
        if not heroes:
            return None
        bundled = portraits.hero_icons()
        extra = portraits.client_icons()
        imgs: dict[str, list] = {}
        for hid, h in heroes.items():
            shid = str(hid)
            alias = h.get("alias")
            raw = bundled.get(alias) if alias else None
            if raw:
                img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    imgs.setdefault(shid, []).append(img)
            if extra and shid in extra:
                imgs.setdefault(shid, []).append(extra[shid])
        if imgs:
            self._icon_bank = portraits.IconBank(imgs)
        return getattr(self, "_icon_bank", None)

    def scan_scoreboard(self, img, *, kda_reader=None, skip_chrome_gate: bool = False) -> dict | None:
        """模块 C2：识别局内 Tab 记分板（10 人头像 + 装备 + 敌方 KDA），跨帧增量合并并联动动态威胁防装。"""
        if not getattr(self.settings, "enemy_rules", True):
            return None
        hero_bank = self._ensure_hero_bank()
        item_bank = self._ensure_item_bank()
        if hero_bank is None:
            return None
        from .vision import scoreboard as sb_mod

        if kda_reader is None:
            try:
                from .vision.ocr import OCR
                kda_reader = OCR.get().recognize
            except Exception:
                kda_reader = None

        raw = sb_mod.read_scoreboard(
            img,
            hero_bank,
            item_bank,
            kda_reader=kda_reader,
            skip_chrome_gate=skip_chrome_gate,
            my_hero_id=self.state.get("hero_id"),
            known_ally_ids=self._known_ally_ids(),
        )
        if not raw.get("open"):
            return None
        tracker = getattr(self, "_scoreboard_tracker", None)
        if tracker is None:
            tracker = sb_mod.ScoreboardTracker()
            self._scoreboard_tracker = tracker
        snap = tracker.observe(raw)
        if not snap:
            return None
        with self._lock:
            self.state["scoreboard"] = snap
            sb_allies = [str(x) for x in (snap.get("ally_ids") or ()) if x]
            if sb_allies:
                cur_allies = [str(x) for x in (self.state.get("allies") or ()) if x]
                if len(sb_allies) >= len(cur_allies):
                    self.state["allies"] = sb_allies[:5]
                else:
                    merged_allies = list(cur_allies)
                    for hid in sb_allies:
                        if hid not in merged_allies and len(merged_allies) < 5:
                            merged_allies.append(hid)
                    self.state["allies"] = merged_allies[:5]
            my_hid = str(self.state.get("hero_id") or "")
            offer_history = list(self.state.get("offer_history") or ())
        # 双重巩固机制：Tab 记分板打开时同步扫描玩家所在行的 3×2 已选海克斯图标，自动纠正选卡误记与重复记录
        if my_hid:
            ally_side = str(raw.get("ally_side") or snap.get("ally_side") or "left")
            my_row_idx = None
            for r in (raw.get("allies") or snap.get("allies") or ()):
                if isinstance(r, dict) and str(r.get("hero_id") or "") == my_hid:
                    my_row_idx = int(r.get("slot", -1))
                    break
            if my_row_idx is not None and 0 <= my_row_idx < 5:
                try:
                    confirmed_rows = sb_mod.read_my_augments(
                        img,
                        ally_side=ally_side,
                        my_row_idx=my_row_idx,
                        offer_history=offer_history,
                    )
                    if confirmed_rows:
                        self.reconcile_picked_augments(
                            [str(x["augment_id"]) for x in confirmed_rows if x.get("augment_id")],
                            source="tab_scoreboard",
                        )
                except Exception:
                    log.debug("Tab 记分板海克斯双重巩固扫描跳过", exc_info=True)
        enemy_rows = snap.get("enemies") or []
        if any(isinstance(r, dict) and r.get("hero_id") for r in enemy_rows):
            self.set_enemies(
                None,
                source="scoreboard_ocr",
                scoreboard=snap,
                slot_entries=enemy_rows,
                require_scoreboard_confirm=True,
            )
        elif self.state.get("enemies"):
            # 敌方已在加载页/手动确认，按 Tab 补齐我方实时数据时同步刷新双边态势
            existing_ids = [str(h["hero_id"]) for h in ((self.state.get("enemies") or {}).get("heroes") or ()) if h.get("hero_id")]
            if existing_ids:
                self.set_enemies(
                    existing_ids,
                    source=(self.state.get("enemies") or {}).get("source") or "loading_ocr",
                    scoreboard=snap,
                )
        return snap

    def rescan_teammates(self) -> None:
        """清除选人阶段已缓存的队友视觉结果并重新扫描；保留本局 session 去重集，绝不重复累计同队次数。"""
        with self._lock:
            self._teammates_cache = None
            if getattr(self, "_teammate_tracker", None) is not None:
                self._teammate_tracker.reset()
            cs = self.state.get("champ_select")
            if isinstance(cs, dict) and "teammates" in cs:
                cs = {**cs, "teammates": [], "teammates_status": "scanning"}
                self.state["champ_select"] = cs

    def _ensure_item_bank(self):
        if getattr(self, "_item_bank", None) is not None:
            return self._item_bank
        lock = getattr(self, "_item_bank_lock", None)
        with (lock if lock is not None else nullcontext()):
            if getattr(self, "_item_bank", None) is None:
                from .vision.shop import ItemIconBank
                cache_dir = getattr(self, "home", None)
                item_dir = (cache_dir / "data" / "img" / "item") if cache_dir else None
                meta = getattr(self.store, "item_metadata", None)
                if not isinstance(meta, dict) or not meta:
                    ds = getattr(self.store, "dataset", None)
                    meta = ds.optional_table("item_metadata.json") if ds is not None and hasattr(ds, "optional_table") else None
                preferred = {str(k) for k in meta} if isinstance(meta, dict) and meta else None
                bank = ItemIconBank.from_bundled(item_dir, preferred_ids=preferred)
                if len(bank):
                    self._item_bank = bank
                    log.info("装备图标库：%d 件", len(bank))
        return getattr(self, "_item_bank", None)

    def _notebook(self) -> teammate_profile.TeammateNotebook:
        nb = getattr(self, "_teammate_notebook", None)
        if nb is None:
            home = getattr(self, "home", None) or app_home()
            nb = teammate_profile.TeammateNotebook(home / "data" / "teammates_notes.json")
            self._teammate_notebook = nb
        return nb

    def _lcu(self) -> lcu_readonly.ReadOnlyLCUClient:
        cli = getattr(self, "_lcu_client", None)
        cdir = str(getattr(self.settings, "lcu_client_dir", "") or "")
        if cli is None:
            cli = lcu_readonly.ReadOnlyLCUClient(client_dir=cdir)
            self._lcu_client = cli
        else:
            cli.set_client_dir(cdir)
        return cli

    def _merge_teammate_entries(self, base: list[dict], extra: list[dict]) -> list[dict]:
        """合并 OCR 与本机只读 LCU 的队友列表：LCU 权威数据优先排前（绝不被 OCR 挤掉），并按 #编号 合并去重。"""
        all_entries = [e for e in (*(base or ()), *(extra or ())) if isinstance(e, dict)]
        # LCU 权威条目排在前面，避免 OCR 漏符号（如「7宗罪、懒惰」→「7宗罪懒惰」）占满 4 个槽位把 LCU 截断
        all_entries.sort(key=lambda e: 0 if e.get("source") == "lcu_readonly" else 1)
        by_key: dict[str, dict] = {}
        tag_to_key: dict[str, str] = {}
        order: list[str] = []
        for entry in all_entries:
            raw = str(entry.get("raw_name") or "").strip()
            key = teammate_profile.normalize_id(raw)
            if not key:
                continue
            tag = key.rsplit("#", 1)[1] if "#" in key else ""
            canon_key = key if key in by_key else (tag_to_key.get(tag) if (tag and len(tag) >= 3) else None)
            if canon_key is None:
                by_key[key] = {**entry, "raw_name": raw}
                order.append(key)
                if tag and len(tag) >= 3:
                    tag_to_key[tag] = key
            else:
                merged = {**by_key[canon_key]}
                if entry.get("source") == "lcu_readonly":
                    merged["raw_name"] = raw
                    merged["source"] = "lcu_readonly"
                if entry.get("puuid"):
                    merged["puuid"] = entry["puuid"]
                if entry.get("champion_id"):
                    merged["champion_id"] = entry["champion_id"]
                if entry.get("cell_id") is not None:
                    merged["cell_id"] = entry["cell_id"]
                if entry.get("summary") is not None:
                    merged["summary"] = entry["summary"]
                if entry.get("history_status"):
                    merged["history_status"] = entry["history_status"]
                by_key[canon_key] = merged
        return [by_key[k] for k in order[:4]]

    def sync_lcu_self(self, *, force: bool = False) -> dict | None:
        """通过本机只读 LCU 读取当前登录账号的近期大乱斗胜率摘要。"""
        if not getattr(self.settings, "lcu_readonly_history", True):
            return None
        heroes_map = getattr(getattr(self, "store", None), "heroes", None) or {}
        prof = self._lcu().fetch_self_profile(heroes_map=heroes_map, force=force)
        if prof is not None:
            self._set(self_stats=prof)
        return prof

    def sync_lcu_champ_select_teammates(self, *, force: bool = False) -> list[dict] | None:
        """通过本机只读 LCU 拉取选人同队 4 名队友及本区近期战绩，并与本地避坑/同队记忆合并。"""
        if not getattr(self.settings, "lcu_readonly_history", True):
            return None
        heroes_map = getattr(getattr(self, "store", None), "heroes", None) or {}
        lcu = self._lcu()
        lf = lcu._ensure_lockfile()
        if lf is not None:
            lf_src = str(lf.path.parent) if lf.path is not None else f"LeagueClientUx(port={lf.port})"
            if getattr(self, "_last_lcu_dir_log", None) != lf_src:
                self._last_lcu_dir_log = lf_src
                log.info("选人只读 LCU 已连接：%s", lf_src)
        lcu_mates = lcu.fetch_champ_select_teammates(heroes_map=heroes_map)
        if not lcu_mates:
            has_lf = lf is not None or lcu._ensure_lockfile() is not None
            reason = getattr(lcu_readonly, "last_discover_reason", lambda: "")()
            if not has_lf and reason == "need_admin":
                st_msg = "need_admin"
                hint = "检测到 LeagueClientUx.exe 以管理员权限运行，请右键「以管理员身份运行」好哥们布隆"
            elif not has_lf:
                st_msg = "no_lockfile"
                hint = "未找到有效 lockfile/LCU 进程，可在设置指定客户端目录"
            else:
                st_msg = "no_session"
                hint = "不在选人会话或返回空"
            if getattr(self, "_last_lcu_cs_log", None) != st_msg:
                self._last_lcu_cs_log = st_msg
                log.info("选人只读 LCU 暂未取到队友战绩（状态：%s）", hint)
            return None
        ok_cnt = sum(1 for m in lcu_mates if m.get("summary"))
        log_sig = (len(lcu_mates), ok_cnt)
        if getattr(self, "_last_lcu_cs_log", None) != log_sig:
            self._last_lcu_cs_log = log_sig
            log.info("选人只读 LCU 已识别 %d 名队友，其中 %d 名有本区近期战绩", len(lcu_mates), ok_cnt)
        nb = self._notebook()
        nb.record_seen(
            [m["raw_name"] for m in lcu_mates if m.get("raw_name")],
            session_id=getattr(self, "_match_session_id", 1),
        )
        for m in lcu_mates:
            if m.get("summary") is not None:
                nb.store_summary(m["raw_name"], m["summary"])
        with self._lock:
            cs = self.state.get("champ_select")
            existing = list((cs or {}).get("teammates") or ())
            merged = self._merge_teammate_entries(existing, lcu_mates)
            enriched = nb.enrich(merged)
            self.state["match_teammates"] = enriched
            self.state["last_match_teammates"] = []
            if isinstance(cs, dict):
                self.state["champ_select"] = {
                    **cs,
                    "teammates": enriched,
                    "teammates_status": "lcu_readonly",
                }
        return enriched

    def _schedule_lcu_poll(self, *, in_champ_select: bool) -> None:
        """在客户端前台时后台轻量只读轮询 LCU（不阻塞主扫描线程，绝不写客户端）。"""
        if not getattr(self.settings, "lcu_readonly_history", True):
            return
        now = time.monotonic()
        want_self = (now - getattr(self, "_last_lcu_self_at", 0.0)) >= 120.0
        want_cs = in_champ_select and (now - getattr(self, "_last_lcu_cs_at", 0.0)) >= 3.5
        if not want_self and not want_cs:
            return
        if getattr(self, "_lcu_busy", False):
            return
        self._lcu_busy = True
        if want_self:
            self._last_lcu_self_at = now
        if want_cs:
            self._last_lcu_cs_at = now

        def _worker() -> None:
            try:
                if want_self:
                    self.sync_lcu_self()
                if want_cs:
                    self.sync_lcu_champ_select_teammates()
            except Exception:
                log.debug("本机只读 LCU 查询跳过", exc_info=True)
            finally:
                self._lcu_busy = False

        threading.Thread(target=_worker, name="lcu_readonly_poll", daemon=True).start()

    def set_teammate_tag(self, raw_name: str, tag: str | None) -> dict:
        """为识别到的队友打本机快捷标签（如「避坑」/「稳/大腿」，纯离线保存），并同步刷新当前名片。"""
        info = self._notebook().set_tag(raw_name, tag)
        with self._lock:
            cs = self.state.get("champ_select")
            if isinstance(cs, dict) and cs.get("teammates"):
                self.state["champ_select"] = {
                    **cs,
                    "teammates": self._notebook().enrich(cs["teammates"]),
                }
            if self.state.get("match_teammates"):
                self.state["match_teammates"] = self._notebook().enrich(self.state["match_teammates"])
            if self.state.get("last_match_teammates"):
                self.state["last_match_teammates"] = self._notebook().enrich(self.state["last_match_teammates"])
        return info

    def set_teammate_note(self, raw_name: str, note: str) -> dict:
        """为队友写本机避坑/备注说明，并刷新当前名片预警。"""
        info = self._notebook().set_note(raw_name, note)
        with self._lock:
            cs = self.state.get("champ_select")
            if isinstance(cs, dict) and cs.get("teammates"):
                self.state["champ_select"] = {
                    **cs,
                    "teammates": self._notebook().enrich(cs["teammates"]),
                }
            if self.state.get("match_teammates"):
                self.state["match_teammates"] = self._notebook().enrich(self.state["match_teammates"])
            if self.state.get("last_match_teammates"):
                self.state["last_match_teammates"] = self._notebook().enrich(self.state["last_match_teammates"])
        return info

    def record_match_outcome(self, won: bool) -> int:
        """登记本局胜负，累计本机同队队友胜率（供下把重逢避坑预警使用）。"""
        with self._lock:
            mates = list(
                self.state.get("match_teammates")
                or self.state.get("last_match_teammates")
                or ()
            )
            if not mates:
                mates = list(((self.state.get("champ_select") or {}).get("teammates") or ()))
            names = [str(m.get("raw_name") or "") for m in mates if isinstance(m, dict) and m.get("raw_name")]
        updated = self._notebook().record_match_result(names, won=bool(won))
        if updated:
            with self._lock:
                cs = self.state.get("champ_select")
                if isinstance(cs, dict) and cs.get("teammates"):
                    self.state["champ_select"] = {
                        **cs,
                        "teammates": self._notebook().enrich(cs["teammates"]),
                    }
                if self.state.get("match_teammates"):
                    self.state["match_teammates"] = self._notebook().enrich(self.state["match_teammates"])
                if self.state.get("last_match_teammates"):
                    self.state["last_match_teammates"] = self._notebook().enrich(self.state["last_match_teammates"])
        return updated

    def update_teammate_summary(self, raw_name: str, payload: dict | None) -> dict | None:
        """写入单个队友的结构化战绩摘要（来自可选外部查询源）并刷新名片状态。"""
        norm = self._notebook().store_summary(raw_name, payload)
        if norm is not None:
            with self._lock:
                cs = self.state.get("champ_select")
                if isinstance(cs, dict) and cs.get("teammates"):
                    self.state["champ_select"] = {
                        **cs,
                        "teammates": self._notebook().enrich(cs["teammates"]),
                    }
        return norm

    def _schedule_teammate_summaries(self, mates: list[dict], *, force: bool = False, now: float | None = None) -> bool:
        """仅当显式配置外部战绩端点时，异步拉取未缓存队友的近期战绩摘要（带失败指数退避；force=True 绕过退避）。"""
        endpoint = teammate_profile.configured_endpoint(getattr(self, "settings", None))
        if not endpoint:
            return False
        token = teammate_profile.configured_token(getattr(self, "settings", None))
        nb = self._notebook()
        fetching = getattr(self, "_teammate_fetching", None)
        if fetching is None:
            fetching = set()
            self._teammate_fetching = fetching
        failures = getattr(self, "_teammate_failures", None)
        if failures is None:
            failures = {}
            self._teammate_failures = failures
        cur_now = time.monotonic() if now is None else float(now)
        pending: list[str] = []
        with self._lock:
            for m in mates:
                rid = teammate_profile.normalize_id(m.get("raw_name") or "")
                if not rid or rid in fetching:
                    continue
                if not force:
                    if nb.get_cached_summary(rid) is not None:
                        continue
                    fail = failures.get(rid)
                    if fail and cur_now < float(fail.get("next_retry_at") or 0.0):
                        continue
                fetching.add(rid)
                pending.append(rid)
        if not pending:
            return True

        def _worker() -> None:
            for rid in pending:
                if self._stop.is_set():
                    break
                summary = None
                try:
                    summary = teammate_profile.fetch_external_summary(rid, endpoint, token=token)
                    if summary is not None:
                        with self._lock:
                            failures.pop(rid, None)
                        self.update_teammate_summary(rid, summary)
                    else:
                        fail_at = time.monotonic()
                        with self._lock:
                            prev = failures.get(rid) or {}
                            retries = int(prev.get("retries") or 0) + 1
                            backoff = min(TEAMMATE_BACKOFF_MAX_S, TEAMMATE_BACKOFF_BASE_S * (2 ** (retries - 1)))
                            failures[rid] = {
                                "failed_at": fail_at,
                                "retries": retries,
                                "backoff_s": backoff,
                                "next_retry_at": fail_at + backoff,
                            }
                except Exception:
                    fail_at = time.monotonic()
                    with self._lock:
                        prev = failures.get(rid) or {}
                        retries = int(prev.get("retries") or 0) + 1
                        backoff = min(TEAMMATE_BACKOFF_MAX_S, TEAMMATE_BACKOFF_BASE_S * (2 ** (retries - 1)))
                        failures[rid] = {
                            "failed_at": fail_at,
                            "retries": retries,
                            "backoff_s": backoff,
                            "next_retry_at": fail_at + backoff,
                        }
                finally:
                    with self._lock:
                        fetching.discard(rid)

        threading.Thread(target=_worker, name="teammate_summary", daemon=True).start()
        return True

    def refresh_teammate_summaries(self, *, force: bool = True) -> bool:
        """用户点击「手动查战绩」时优先走本机只读 LCU，未连上再走显式配置的外部接口。"""
        ran_lcu = False
        if getattr(self.settings, "lcu_readonly_history", True):
            self.sync_lcu_self(force=force)
            if self.sync_lcu_champ_select_teammates(force=force):
                ran_lcu = True
        cs = self.state.get("champ_select") or {}
        mates = [m for m in (cs.get("teammates") or ()) if isinstance(m, dict) and m.get("raw_name")]
        if not mates:
            return ran_lcu
        ran_ext = self._schedule_teammate_summaries(mates, force=force)
        return ran_lcu or ran_ext

    def scan_teammates(self, img, detect=None, memo=None) -> tuple[list[dict], str]:
        """模块 E1/E2：读取选人界面左下角聊天框队友 ID，并附加本机标签、同队次数与可选外部摘要。"""
        if not getattr(self.settings, "teammate_ocr", True):
            return [], "disabled"
        from .vision import teammates as tm_mod
        tracker = getattr(self, "_teammate_tracker", None)
        if tracker is None:
            tracker = tm_mod.TeammateTracker()
            self._teammate_tracker = tracker
        nb = self._notebook()
        if tracker.done:
            enriched = nb.enrich(tracker.snapshot())
            self._schedule_teammate_summaries(enriched)
            return enriched, tracker.status
        if detect is None:
            from .vision.ocr import OCR
            detect = OCR.get().detect
        mates, status = tm_mod.read_chat(img, detect, tracker=tracker, memo=memo)
        if mates:
            nb.record_seen(
                [m["raw_name"] for m in mates if m.get("raw_name")],
                session_id=getattr(self, "_match_session_id", 1),
            )
            mates = nb.enrich(mates)
            self._schedule_teammate_summaries(mates)
        return mates, status

    def scan_loading_enemies(self, img, *, name_reader=None, portrait_boxes=None, name_boxes=None) -> dict | None:
        """模块 C：加载界面按物理卡槽 0–4 识别上下两排 10 名英雄（自动判定蓝/红方敌我 + 皮肤名后缀解析）。"""
        if not getattr(self.settings, "enemy_rules", True):
            return None
        existing = self.state.get("enemies")
        if existing and existing.get("source") == "manual" and len(existing.get("heroes") or ()) >= 5:
            return existing
        from .vision import loading
        tracker = getattr(self, "_loading_tracker", None)
        if tracker is None:
            tracker = loading.LoadingTracker()
            self._loading_tracker = tracker
        if tracker.done:
            return existing
        reader = self._read_loading_hero_name if name_reader is None else (None if name_reader is False else name_reader)
        if portrait_boxes is None and name_boxes is None:
            res = loading.read_loading_screen(
                img,
                getattr(self, "_icon_bank", None),
                name_reader=reader,
                my_hero_id=self.state.get("hero_id"),
                known_ally_ids=self._known_ally_ids(),
            )
            found = res["enemies"]
            ally_ids = [str(s["hero_id"]) for s in (res.get("allies") or ()) if isinstance(s, dict) and s.get("hero_id")]
            if ally_ids:
                with self._lock:
                    if len(ally_ids) >= len(self.state.get("allies") or ()):
                        self.state["allies"] = ally_ids[:5]
            self_hid = res.get("self_hero_id")
            if self_hid and not self.state.get("hero_id") and not getattr(self, "_manual_hero", False):
                self._set_hero_auto(str(self_hid), "loading_ocr")
        else:
            kwargs = {}
            if portrait_boxes is not None:
                kwargs["portrait_boxes"] = portrait_boxes
            if name_boxes is not None:
                kwargs["name_boxes"] = name_boxes
            found = loading.read_enemies(img, getattr(self, "_icon_bank", None), name_reader=reader, **kwargs)
        locked = tracker.observe(found)
        if locked:
            return self.set_enemies(locked, source="loading_ocr", slot_entries=tracker.slot_details)
        return None

    def _complete_item_ids(self) -> frozenset[str]:
        """缓存全量大件成装 ID 集合（用于关店期间「大件成装只进不出」防误删保护）。"""
        ds = getattr(self.store, "dataset", None)
        items_tbl = getattr(self.store, "items", None)
        cache = getattr(self, "_complete_items_cache", None)
        if cache is not None and cache[0] is ds and cache[1] is items_tbl:
            return cache[2]
        out: set[str] = set()
        if ds is not None and hasattr(ds, "optional_table"):
            meta = ds.optional_table("item_metadata.json")
            if isinstance(meta, dict):
                for iid, info in meta.items():
                    if not isinstance(info, dict):
                        continue
                    cat = info.get("category")
                    price = int(info.get("price") or 0)
                    if cat == "complete_equipment" or price >= 2000:
                        out.add(str(iid))
        if isinstance(items_tbl, dict):
            for iid, info in items_tbl.items():
                if not isinstance(info, dict):
                    continue
                try:
                    price = int(info.get("price") or 0)
                except (TypeError, ValueError):
                    price = 0
                if price >= 2000:
                    out.add(str(iid))
        frozen = frozenset(out)
        self._complete_items_cache = (ds, items_tbl, frozen)
        return frozen

    def scan_inventory(
        self,
        img,
        *,
        layout=None,
        frame_size: tuple[int, int] | None = None,
        crop_origin: tuple[int, int] = (0, 0),
        low_quality: bool = False,
        shop_open: bool = False,
    ) -> dict | None:
        """独立扫描底部 6 格装备栏并更新 state['inventory']（与商店是否打开解耦；关店期间大件成装只进不出）。"""
        if not getattr(self.settings, "shop_overlay", True):
            return None
        bank = self._ensure_item_bank()
        if bank is None or not len(bank):
            return None
        from .vision import shop as shop_mod
        if getattr(self, "_shop_view_cache", None) is None:
            self._shop_view_cache = shop_mod.ShopViewCache()
        inv = shop_mod.read_inventory(
            img,
            bank,
            layout=layout or shop_mod.DEFAULT_LAYOUT,
            view_cache=self._shop_view_cache,
            frame_size=frame_size,
            crop_origin=crop_origin,
        )
        inv_snap = self._inventory_tracker_obj().observe(
            inv["items"],
            scores=inv["scores"],
            missing_slots=inv["missing_slots"],
            slot_items=inv.get("slot_items"),
            occluded_slots=inv.get("occluded_slots"),
            source="hud_inventory",
            low_quality=low_quality,
            shop_open=shop_open,
            locked_item_ids=self._complete_item_ids(),
        )
        self._set(inventory=inv_snap)
        return inv_snap

    def scan_shop(
        self,
        img,
        origin: tuple[int, int] = (0, 0),
        *,
        anchor_reader=None,
        layout=None,
        publish_guard=None,
    ) -> dict | None:
        """模块 B：识别局内商店格子与已购装备，并融合单件统计、顺位和规则推荐写入 state['shop'] 与 state['inventory']。"""
        if not getattr(self.settings, "shop_overlay", True):
            self._set(shop=None)
            return None
        bank = self._ensure_item_bank()
        if bank is None or not len(bank):
            return None
        from .vision import shop as shop_mod
        if getattr(self, "_shop_view_cache", None) is None:
            self._shop_view_cache = shop_mod.ShopViewCache()
        live_stats = self.state.get("live_stats")
        skip_scale_search = bool(isinstance(live_stats, dict) and not (live_stats.get("owned_items") or ()))
        raw = shop_mod.read_shop(
            img,
            bank,
            origin,
            layout=layout or shop_mod.DEFAULT_LAYOUT,
            anchor_reader=anchor_reader,
            view_cache=self._shop_view_cache,
            skip_scale_search=skip_scale_search,
        )
        if not raw.get("open"):
            if getattr(self, "_shop_view_cache", None) is not None:
                self._shop_view_cache.clear_live()
            if self.state.get("shop") is not None:
                self._set(shop=None)
            return None

        quality = raw.get("quality") or "ok"
        inv_meta = raw.get("inventory_meta") or {}
        inv_snap = self._inventory_tracker_obj().observe(
            raw.get("owned_items") or [],
            scores=inv_meta.get("scores"),
            missing_slots=inv_meta.get("missing_slots"),
            slot_items=inv_meta.get("slot_items"),
            occluded_slots=inv_meta.get("occluded_slots"),
            source=inv_meta.get("source") or "hud_inventory",
            low_quality=(quality == "degraded"),
            shop_open=True,
            locked_item_ids=self._complete_item_ids(),
        )
        confirmed_owned = list(inv_snap["confirmed"])
        if self.state.get("shop_recommend_paused"):
            if self.state.get("shop") is not None:
                self._set(shop=None, inventory=inv_snap)
            else:
                self._set(inventory=inv_snap)
            return None
        rec = self.shop_recommendations(owned_items=confirmed_owned)
        by_id = {str(it["item_id"]): it for it in (rec or {}).get("items", [])}
        next_id = (rec or {}).get("next_recommended_id")
        next_info = (by_id.get(str(next_id)) or {}) if next_id else {}
        next_name = next_info.get("name") if next_id else None
        build_stage = (rec or {}).get("build_stage") or "core_1"
        stage_label = (rec or {}).get("stage_label") or ""
        starter_ids = [str(x) for x in ((rec or {}).get("starter_ids") or ())]
        starter_set = set(starter_ids)
        next_components = list((rec or {}).get("next_components") or ())
        comp_by_id = {str(c["item_id"]): c for c in next_components}
        owned_set = set(confirmed_owned)
        enriched_slots = []
        visible_ids: set[str] = set()
        for slot in raw["slots"]:
            iid = str(slot["item_id"])
            visible_ids.add(iid)
            info = by_id.get(iid) or {}
            is_owned = bool(info.get("owned", iid in owned_set))
            is_skipped = bool(info.get("skipped"))
            is_next = bool(next_id and iid == next_id and not is_owned and not is_skipped)
            comp_info = comp_by_id.get(iid)
            is_starter = bool(build_stage == "start" and iid in starter_set and not is_owned and not is_skipped)
            is_component = bool(comp_info is not None and not is_owned and not is_next and not is_skipped)
            enriched_slots.append({
                **slot,
                "name": info.get("name") or (comp_info or {}).get("name"),
                "pick": None if is_skipped else info.get("pick"),
                "win": info.get("win"),
                "games": info.get("games"),
                "order": None if is_skipped else info.get("order"),
                "owned": is_owned,
                "skipped": is_skipped,
                "low_sample": bool(info.get("low_sample", False)),
                "source": "stats" if is_skipped else info.get("source", "stats"),
                "rule_id": None if is_skipped else info.get("rule_id"),
                "badge_label": None if is_skipped else info.get("badge_label"),
                "rule_reason": None if is_skipped else info.get("rule_reason"),
                "disclaimer": None if is_skipped else info.get("disclaimer"),
                "crit_overflow": False if (is_skipped or is_owned) else bool(info.get("crit_overflow")),
                "crit_warning": None if (is_skipped or is_owned) else info.get("crit_warning"),
                "is_next": is_next,
                "is_starter": is_starter,
                "is_component": is_component,
                "builds_into": str(next_id) if is_component and next_id else None,
                "builds_into_name": next_name if is_component else None,
            })

        # 若下一件核心推荐不在当前可见商店格子中，生成「←/→ 分类切换指引」
        nav_hint = None
        if next_id and str(next_id) not in visible_ids and str(next_id) not in owned_set:
            target_cat = shop_mod.infer_item_category(next_info.get("types"))
            target_label = shop_mod.CATEGORY_CN.get(target_cat, "全部")
            target_idx = shop_mod.CATEGORY_INDEX.get(target_cat, 0)
            ord_n = next_info.get("order")
            ord_tag = f"#{ord_n} " if ord_n else ""
            disp_name = next_name or str(next_id)
            shop_tab = raw.get("shop_tab") or "all"
            active_cat = raw.get("active_category")
            active_idx = raw.get("active_category_idx")
            cat_boxes = raw.get("category_boxes") or {}
            if shop_tab == "recommended":
                direction = "switch_all"
                target_box = raw.get("all_items_tab_box")
                text = f"→ 切「所有物品 → {target_label}」找 {ord_tag}{disp_name}"
            elif active_idx is not None and target_idx < active_idx:
                direction = "left"
                target_box = cat_boxes.get(target_cat)
                text = f"← 往左切「{target_label}」找 {ord_tag}{disp_name}"
            elif active_idx is not None and target_idx > active_idx:
                direction = "right"
                target_box = cat_boxes.get(target_cat)
                text = f"→ 往右切「{target_label}」找 {ord_tag}{disp_name}"
            elif active_cat == target_cat:
                direction = "scroll"
                target_box = cat_boxes.get(target_cat)
                text = f"↓ 在「{target_label}」内向下滚动找 {ord_tag}{disp_name}"
            else:
                direction = "right"
                target_box = cat_boxes.get(target_cat)
                text = f"📍 去「{target_label}」分类找 {ord_tag}{disp_name}"
            nav_hint = {
                "item_id": str(next_id),
                "item_name": disp_name,
                "order": ord_n,
                "target_category": target_cat,
                "target_label": target_label,
                "direction": direction,
                "target_box": target_box,
                "text": text,
            }

        shop_state = {
            "open": True,
            "quality": quality,
            "stable": quality == "ok",
            "hero_id": (rec or {}).get("hero_id") or self.state.get("hero_id"),
            "band_label": (rec or {}).get("band_label", "全体"),
            "active_route_index": int((rec or {}).get("active_route_index") or 0),
            "owned_items": confirmed_owned,
            "next_recommended_id": next_id,
            "build_stage": build_stage,
            "stage_label": stage_label,
            "starter_ids": starter_ids,
            "next_components": next_components,
            "slots": enriched_slots,
            "shop_tab": raw.get("shop_tab") or "all",
            "active_category": raw.get("active_category"),
            "anchor_px": raw.get("anchor_px"),
            "nav_hint": nav_hint,
            "rule_adjustments": (rec or {}).get("rule_adjustments") or [],
            "counter_tips": (rec or {}).get("counter_tips") or [],
            "augment_synergies": (rec or {}).get("augment_synergies") or [],
            "hud_scale": raw.get("hud_scale", 1.0),
            "timing_ms": raw.get("timing_ms"),
        }
        if callable(publish_guard) and not publish_guard(shop_state):
            if getattr(self, "_shop_view_cache", None) is not None:
                self._shop_view_cache.clear_live()
            self._shop_anchor_fp = None
            if self.state.get("shop") is not None:
                self._set(shop=None, inventory=inv_snap)
            else:
                self._set(inventory=inv_snap)
            return None
        self._set(shop=shop_state, inventory=inv_snap)
        return shop_state

    def _aux_ingame_tick(self, rect) -> None:
        """对局空闲时低频辅助扫描（仅保留模块 C 加载页敌方识别）。

        商店状态由独立线程 `_shop_loop`（使用 mask=False 原始截屏）唯一负责写入，
        此处绝不调用 `scan_shop()` 或修改 `state['shop']`，彻底避免遮罩截图导致的双线程闪烁闭环。
        """
        if not hasattr(self, "_lock") or not hasattr(self, "store"):
            return
        now = time.monotonic()
        existing_enemies = self.state.get("enemies")
        manual_full = bool(
            existing_enemies
            and existing_enemies.get("source") == "manual"
            and len(existing_enemies.get("heroes") or ()) >= 5
        )
        need_enemies = (
            getattr(self.settings, "enemy_rules", True)
            and not manual_full
            and not (getattr(self, "_loading_tracker", None) and self._loading_tracker.done)
        )
        need_minimap = (
            float(getattr(self.settings, "minimap_width_ratio", 0.0) or 0.0) <= 0.0
            and not (getattr(self, "_minimap_tracker", None) and self._minimap_tracker.done)
            and not (self.state.get("shop") or {}).get("open")
        )
        if not need_enemies and not need_minimap:
            return
        speed = getattr(self.settings, "speed_factor", 1.0)
        interval = 0.60 * speed
        if now - getattr(self, "_last_aux_scan", 0.0) < interval:
            return
        self._last_aux_scan = now
        try:
            from .vision import capture, loading
            frame = capture.grab(rect)
            if capture.is_blank(frame):
                return
            is_loading = loading.looks_like_loading_screen(frame)
            if need_enemies and is_loading:
                self.scan_loading_enemies(frame, name_reader=self._read_loading_hero_name)
            elif need_minimap and not is_loading:
                self._observe_minimap_scale(frame)
        except Exception:
            log.debug("局内加载页/小地图辅助识别跳过", exc_info=True)

    def _observe_minimap_scale(self, frame) -> float | None:
        """首次进入真实对局时检测右下角小地图缩放比例，连续 2 帧一致后持久化到设置，后续一直沿用。"""
        from .vision import minimap

        tracker = getattr(self, "_minimap_tracker", None)
        if tracker is None:
            tracker = minimap.MinimapScaleTracker()
            self._minimap_tracker = tracker
        ratio = tracker.observe(frame)
        if ratio is not None:
            self.settings.minimap_width_ratio = ratio
            if hasattr(self.settings, "save"):
                self.settings.save()
            log.info(
                "右下角小地图宽度比例已首次校准并持久化：%.4f（约 %.0f%% 默认比例）",
                ratio,
                ratio / minimap.DEFAULT_MINIMAP_RATIO * 100.0,
            )
        return ratio

    def _shop_loop_step(
        self,
        rect,
        *,
        now: float | None = None,
        last_full_shop: float = 0.0,
        last_sb_scan: float = 0.0,
        last_inv_scan: float = 0.0,
    ) -> tuple[float, float, float]:
        """执行一轮 `_shop_loop` 扫描（商店顶栏门控 + 全帧商店识别 + 关店低频背包扫描 + Tab 记分板）。"""
        from .vision import capture
        from .vision import scoreboard as sb_mod
        from .vision import shop as shop_mod

        cur_now = time.monotonic() if now is None else float(now)
        want_shop = getattr(self.settings, "shop_overlay", True) and bool(self.state.get("hero_id"))
        want_sb = getattr(self.settings, "enemy_rules", True)
        shop_open = bool((self.state.get("shop") or {}).get("open"))
        shop_hit = False

        if want_shop:
            cur_shop_obj = self.state.get("shop") or {}
            apx = cur_shop_obj.get("anchor_px") if shop_open else None
            if (
                isinstance(apx, (list, tuple))
                and len(apx) == 4
                and apx[2] > apx[0]
                and apx[3] > apx[1]
                and apx[0] >= rect.left
                and apx[1] >= rect.top
                and apx[2] <= rect.left + rect.width
                and apx[3] <= rect.top + rect.height
            ):
                ax0, ay0, ax1, ay1 = int(apx[0]), int(apx[1]), int(apx[2]), int(apx[3])
            else:
                ax0, ay0, ax1, ay1 = shop_mod.pixel_box(
                    shop_mod.DEFAULT_LAYOUT.anchor_box,
                    rect.width,
                    rect.height,
                    (rect.left, rect.top),
                    anchor="center",
                )
            strip = None
            if ax1 > ax0 and ay1 > ay0:
                # 商店与装备图标比对不走 OCR，使用 mask=False 彻底消除浮窗外框导致的自遮挡闪烁闭环
                strip = capture.grab(win.Rect(ax0, ay0, ax1 - ax0, ay1 - ay0), mask=False)
                shop_hit = shop_mod.looks_like_shop_chrome_crop(strip)
                # 开店状态下叠加顶栏缩略指纹比对：切页签/买装备仅改局部，按 P 关店整条剧变，彻底防冰面/HDR 误判残影
                if shop_hit and shop_open and getattr(self, "_shop_anchor_fp", None) is not None:
                    if not shop_mod.anchor_matches_fingerprint(strip, self._shop_anchor_fp):
                        shop_hit = False
            if not shop_hit:
                self._shop_anchor_fp = None
                self._shop_grid_fp = None
                if getattr(self, "_shop_view_cache", None) is not None:
                    self._shop_view_cache.clear_live()
                if shop_open:
                    # 关店只清除 state['shop']，保留 state['inventory'] 持久化已购进度
                    self._set(shop=None)
            else:
                shop_degraded = (self.state.get("shop") or {}).get("quality") == "degraded"
                base_gap = 0.45 if getattr(self.settings, "low_power_mode", False) else 0.24
                rescan_gap = 0.08 if shop_degraded else base_gap

                # 开店期间轻量检测装备网格区是否发生滚动/切换（<0.5ms），一旦滚动立即突破节流重扫并清旧滞回，消除框偏移
                grid_scrolled = False
                if shop_open and cur_now - last_full_shop < rescan_gap and cur_now - last_full_shop >= 0.05:
                    gx0, gy0, gx1, gy1 = shop_mod.pixel_box(
                        shop_mod.DEFAULT_LAYOUT.grid_region or (0.20, 0.20, 0.52, 0.72),
                        rect.width,
                        rect.height,
                        (rect.left, rect.top),
                        anchor="center",
                    )
                    if gx1 > gx0 and gy1 > gy0:
                        g_crop = capture.grab(win.Rect(gx0, gy0, gx1 - gx0, gy1 - gy0), mask=False)
                        g_fp = shop_mod.anchor_fingerprint(g_crop) if not capture.is_blank(g_crop) else None
                        prev_g_fp = getattr(self, "_shop_grid_fp", None)
                        if g_fp is not None and prev_g_fp is not None and g_fp.shape == prev_g_fp.shape:
                            import numpy as _np
                            if float(_np.mean(_np.abs(g_fp - prev_g_fp))) > 4.5:
                                grid_scrolled = True
                                self._shop_grid_fp = g_fp
                                if getattr(self, "_shop_view_cache", None) is not None:
                                    self._shop_view_cache.clear_live()
                        elif g_fp is not None:
                            self._shop_grid_fp = g_fp

                if not shop_open or grid_scrolled or cur_now - last_full_shop >= rescan_gap:
                    t_grab0 = time.perf_counter()
                    frame = capture.grab(rect, mask=False)
                    grab_ms = (time.perf_counter() - t_grab0) * 1000.0
                    if not capture.is_blank(frame):
                        post_strip_holder: list = []
                        pre_anchor_fp = getattr(self, "_shop_anchor_fp", None)

                        def _verify_still_open(candidate: dict) -> bool:
                            """写回前 <0.3ms 二次复核当前屏幕顶栏 + 指纹，杜绝 scan_shop 计算中途按 P 关店导致的旧帧回写残影。"""
                            # 若独立看门狗在 scan_shop 期间已触发关店，立刻中止回写
                            if shop_open and not bool((self.state.get("shop") or {}).get("open")):
                                return False
                            cand_px = candidate.get("anchor_px")
                            if isinstance(cand_px, (list, tuple)) and len(cand_px) == 4 and cand_px[2] > cand_px[0] and cand_px[3] > cand_px[1]:
                                px0, py0, px1, py1 = int(cand_px[0]), int(cand_px[1]), int(cand_px[2]), int(cand_px[3])
                            else:
                                px0, py0, px1, py1 = ax0, ay0, ax1, ay1
                            if px1 <= px0 or py1 <= py0:
                                return True
                            pstrip = capture.grab(win.Rect(px0, py0, px1 - px0, py1 - py0), mask=False)
                            if not shop_mod.looks_like_shop_chrome_crop(pstrip):
                                return False
                            if shop_open and pre_anchor_fp is not None:
                                if not shop_mod.anchor_matches_fingerprint(pstrip, pre_anchor_fp):
                                    return False
                            post_strip_holder.append(pstrip)
                            return True

                        res = self.scan_shop(frame, (rect.left, rect.top), publish_guard=_verify_still_open)
                        last_full_shop = cur_now
                        last_inv_scan = cur_now
                        if res and res.get("open"):
                            ref_crop = post_strip_holder[0] if post_strip_holder else strip
                            self._shop_anchor_fp = shop_mod.anchor_fingerprint(ref_crop)
                            # 同步记录本次识别后的网格指纹，作为下一次 30ms 滚动检测基准
                            g_reg = shop_mod.DEFAULT_LAYOUT.grid_region or (0.20, 0.20, 0.52, 0.72)
                            g_sub = shop_mod._crop(frame, g_reg, anchor="center")
                            self._shop_grid_fp = shop_mod.anchor_fingerprint(g_sub) if g_sub is not None and getattr(g_sub, "size", 0) else None
                        else:
                            self._shop_anchor_fp = None
                            self._shop_grid_fp = None
                        if not shop_open and res and res.get("open"):
                            timing = res.get("timing_ms") or {}
                            log.debug(
                                "商店首帧识别：grab=%.1fms total=%.1fms slots=%d owned=%d stage=%s hud=%.2f quality=%s",
                                grab_ms,
                                float(timing.get("total") or 0.0),
                                len(res.get("slots") or ()),
                                len(res.get("owned_items") or ()),
                                res.get("build_stage"),
                                float(res.get("hud_scale") or 1.0),
                                res.get("quality"),
                            )

        # 商店关闭时低频（≥1.2s）只抓底部装备栏极小条带，保持 state['inventory'] 实时
        if not shop_hit and want_shop and cur_now - last_inv_scan >= 1.2:
            ix0, iy0, ix1, iy1 = shop_mod.inventory_strip_rect(
                rect.width,
                rect.height,
                (rect.left, rect.top),
                shop_mod.DEFAULT_LAYOUT,
            )
            if ix1 > ix0 and iy1 > iy0:
                last_inv_scan = cur_now
                inv_strip = capture.grab(win.Rect(ix0, iy0, ix1 - ix0, iy1 - iy0), mask=False)
                if not capture.is_blank(inv_strip):
                    self.scan_inventory(
                        inv_strip,
                        frame_size=(rect.width, rect.height),
                        crop_origin=(ix0 - rect.left, iy0 - rect.top),
                    )

        # 商店未打开时，轻量检测 Tab / O 记分板顶栏条带（~100KB，<0.5ms）；短按 Tab 期间按 0.15s 快速采帧
        if not shop_hit and want_sb and cur_now - last_sb_scan >= 0.15:
            sx0, sy0, sx1, sy1 = shop_mod.pixel_box(
                sb_mod.DEFAULT_LAYOUT.header_box,
                rect.width,
                rect.height,
                (rect.left, rect.top),
                anchor="center",
            )
            if sx1 > sx0 and sy1 > sy0:
                sb_strip = capture.grab(win.Rect(sx0, sy0, sx1 - sx0, sy1 - sy0), mask=False)
                if sb_mod.looks_like_scoreboard_chrome_crop(sb_strip):
                    last_sb_scan = cur_now
                    frame = capture.grab(rect, mask=False)
                    if not capture.is_blank(frame):
                        self.scan_scoreboard(frame, skip_chrome_gate=True)

        return last_full_shop, last_sb_scan, last_inv_scan

    def _shop_loop(self) -> None:
        """独立轻量商店 + 底部背包 + Tab 记分板监测线程（state['shop'] 的唯一写入线程）。"""
        from .vision import capture

        last_full_shop = 0.0
        last_sb_scan = 0.0
        last_inv_scan = 0.0
        while not self._stop.is_set():
            if self.state.get("phase") != "ingame":
                if self.state.get("shop") is not None:
                    self._set(shop=None)
                capture.release()
                self._stop.wait(0.4)
                continue
            want_shop = getattr(self.settings, "shop_overlay", True) and bool(self.state.get("hero_id"))
            want_sb = getattr(self.settings, "enemy_rules", True)
            if (not want_shop and not want_sb) or self.state.get("offer") is not None:
                if self.state.get("offer") is not None and self.state.get("shop") is not None:
                    self._set(shop=None)
                self._stop.wait(0.2)
                continue
            hwnd = win.find_game_window()
            rect = win.client_rect(hwnd)
            if not rect or not win.is_foreground(hwnd):
                if self.state.get("shop") is not None:
                    self._set(shop=None)
                self._stop.wait(0.25)
                continue
            try:
                last_full_shop, last_sb_scan, last_inv_scan = self._shop_loop_step(
                    rect,
                    last_full_shop=last_full_shop,
                    last_sb_scan=last_sb_scan,
                    last_inv_scan=last_inv_scan,
                )
            except Exception:
                log.debug("商店/记分板监测线程跳过", exc_info=True)
            # 开店期间按 30ms 极速探针监测顶栏（低配省电模式 60ms），全屏重扫按 rescan_gap 节流
            open_wait = 0.06 if getattr(self.settings, "low_power_mode", False) else 0.03
            closed_wait = 0.28 if getattr(self.settings, "low_power_mode", False) else 0.15
            self._stop.wait(open_wait if (self.state.get("shop") or {}).get("open") else closed_wait)
        capture.release()

    def _shop_close_watchdog_step(self, rect) -> bool:
        """独立 25ms 关店看门狗单步：仅做 <0.4ms 顶栏微裁剪，不受 scan_shop 重计算阻塞。返回 True 表示触发了关店。"""
        from .vision import capture
        from .vision import shop as shop_mod

        cur_shop = self.state.get("shop")
        if not isinstance(cur_shop, dict) or not cur_shop.get("open"):
            return False
        apx = cur_shop.get("anchor_px")
        if (
            isinstance(apx, (list, tuple))
            and len(apx) == 4
            and apx[2] > apx[0]
            and apx[3] > apx[1]
            and apx[0] >= rect.left
            and apx[1] >= rect.top
            and apx[2] <= rect.left + rect.width
            and apx[3] <= rect.top + rect.height
        ):
            ax0, ay0, ax1, ay1 = int(apx[0]), int(apx[1]), int(apx[2]), int(apx[3])
        else:
            ax0, ay0, ax1, ay1 = shop_mod.pixel_box(
                shop_mod.DEFAULT_LAYOUT.anchor_box,
                rect.width,
                rect.height,
                (rect.left, rect.top),
                anchor="center",
            )
        if ax1 <= ax0 or ay1 <= ay0:
            return False
        strip = capture.grab(win.Rect(ax0, ay0, ax1 - ax0, ay1 - ay0), mask=False)
        still_open = shop_mod.looks_like_shop_chrome_crop(strip)
        if still_open and getattr(self, "_shop_anchor_fp", None) is not None:
            if not shop_mod.anchor_matches_fingerprint(strip, self._shop_anchor_fp):
                still_open = False
        if not still_open:
            self._shop_anchor_fp = None
            self._shop_grid_fp = None
            if getattr(self, "_shop_view_cache", None) is not None:
                self._shop_view_cache.clear_live()
            self._set(shop=None)
            return True
        return False

    def _shop_close_watchdog(self) -> None:
        """独立极轻量关店看门狗线程：只在商店打开时以 25ms 频率检测顶栏，彻底消除前期冷启动 scan_shop 导致的关店拖影。"""
        from .vision import capture

        while not self._stop.is_set():
            if self.state.get("phase") != "ingame":
                capture.release()
                self._stop.wait(0.35)
                continue
            cur_shop = self.state.get("shop")
            if not isinstance(cur_shop, dict) or not cur_shop.get("open"):
                self._stop.wait(0.08)
                continue
            hwnd = win.find_game_window()
            rect = win.client_rect(hwnd)
            if not rect or not win.is_foreground(hwnd):
                self._shop_anchor_fp = None
                self._set(shop=None)
                self._stop.wait(0.15)
                continue
            try:
                self._shop_close_watchdog_step(rect)
            except Exception:
                log.debug("关店看门狗单步跳过", exc_info=True)
            self._stop.wait(0.045 if getattr(self.settings, "low_power_mode", False) else 0.025)
        capture.release()

    def search_heroes(self, query: str = "", limit: int = 12) -> list[dict]:
        """供主界面 / ⌘K 搜索与敌方选择器使用：按中文名、称号、别名、拼音/首字母模糊检索。"""
        q = (query or "").strip().lower()
        with getattr(self.store, "_lock", nullcontext()):
            heroes = getattr(self.store, "heroes", None) or {}
            rows = []
            for hid, h in heroes.items():
                name = str(h.get("name") or "")
                nick = str(h.get("nick") or "")
                terms = self.store.hero_terms(hid) if hasattr(self.store, "hero_terms") else [name, nick]
                rank_score = 0
                if q:
                    low_name, low_nick = name.lower(), nick.lower()
                    if low_name == q or low_nick == q:
                        rank_score = 4
                    elif low_name.startswith(q) or low_nick.startswith(q):
                        rank_score = 3
                    elif any(str(t).lower() == q for t in terms):
                        rank_score = 3
                    elif q in low_name or q in low_nick:
                        rank_score = 2
                    elif any(q in str(t).lower() for t in terms):
                        rank_score = 1
                    else:
                        continue
                brief = self.hero_brief(hid)
                rows.append((
                    -rank_score,
                    -(brief.get("win") or 0.0),
                    name,
                    {
                        "id": hid,
                        "name": name,
                        "nick": nick,
                        "roles": list(h.get("roles") or []),
                        "win": brief.get("win"),
                        "rank": brief.get("rank"),
                        "total": brief.get("total"),
                        "grade": brief.get("grade"),
                    },
                ))
            rows.sort(key=lambda x: (x[0], x[1], x[2]))
            return [r[3] for r in rows[: max(1, int(limit))]]

    def skip_recommended_item(self, item_id: str | None = None) -> list[str]:
        """本局跳过指定装备（未传 item_id 时跳过当前 next_recommended_id），并记录本地脱敏反馈事件。"""
        target_id = str(item_id).strip() if item_id else ""
        if not target_id:
            rec = self.shop_recommendations()
            target_id = str((rec or {}).get("next_recommended_id") or "").strip()
        if not target_id:
            return list(self.state.get("skipped_items") or ())
        with self._lock:
            skipped = list(self.state.get("skipped_items") or ())
            if target_id not in skipped:
                skipped.append(target_id)
                self.state["skipped_items"] = skipped
                enemies_prof = ((self.state.get("enemies") or {}).get("profile") or {})
                ev = {
                    "event": "skip_item",
                    "ts": round(time.time(), 1),
                    "hero_id": self.state.get("hero_id"),
                    "item_id": target_id,
                    "picked_augments": list(self.state.get("picked_augments") or ()),
                    "enemy_tags": list(enemies_prof.get("tags") or ()),
                    "owned_items": list((self.state.get("inventory") or {}).get("confirmed") or ()),
                }
                buf = list(self.state.get("build_feedback_events") or ())
                buf.append(ev)
                self.state["build_feedback_events"] = buf[-50:]
            self._shop_memo = None
            self._panel_cache = (None, None)
            return list(self.state["skipped_items"])

    def reset_skipped_items(self) -> None:
        """恢复本局所有已跳过的推荐装备。"""
        with self._lock:
            self.state["skipped_items"] = []
            self._shop_memo = None
            self._panel_cache = (None, None)

    def toggle_shop_recommend_paused(self, paused: bool | None = None) -> bool:
        """本局一键取消/恢复商店出装框选（不想按推荐出装时可随时取消，新开局自动恢复）。"""
        with self._lock:
            new_val = (not bool(self.state.get("shop_recommend_paused"))) if paused is None else bool(paused)
            self.state["shop_recommend_paused"] = new_val
            if new_val:
                self.state["shop"] = None
            self._shop_memo = None
            self._panel_cache = (None, None)
        log.info("局内出装框选：%s", "已取消（本局自由出装）" if new_val else "已恢复推荐框选")
        return new_val

    def set_picked_augments(self, augment_ids: list[str] | set[str] | tuple[str, ...]) -> list[str]:
        """设置本局已选海克斯 ID 列表（去重，最多 6 个），触发海克斯联动出装重算。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in augment_ids or ():
            aid = str(raw).strip()
            if aid and aid not in seen:
                seen.add(aid)
                cleaned.append(aid)
                if len(cleaned) >= 6:
                    break
        with self._lock:
            self.state["picked_augments"] = cleaned
            self._shop_memo = None
            self._panel_cache = (None, None)
            return list(cleaned)

    def add_picked_augment(self, augment_id: str) -> list[str]:
        """追加单个本局已选海克斯 ID。"""
        cur = list(self.state.get("picked_augments") or ())
        aid = str(augment_id or "").strip()
        if aid and aid not in cur:
            cur.append(aid)
        return self.set_picked_augments(cur)

    def toggle_global_shield_encounter(self, on: bool | None = None) -> bool:
        """切换本局「全局护盾奇遇/海克斯（如死亡蜡烛护盾）」状态，开启后立刻触发破盾巨蛇之牙高优推荐。"""
        with self._lock:
            new_val = (not bool(self.state.get("global_shield_encounter"))) if on is None else bool(on)
            self.state["global_shield_encounter"] = new_val
            self._shop_memo = None
            self._panel_cache = (None, None)
            return new_val

    def toggle_picked_augment(self, augment_id: str) -> list[str]:
        """在浮窗快捷条中勾选/取消勾选某个本局已选海克斯，并立即重算联动出装与实时属性建议。"""
        aid = str(augment_id or "").strip()
        cur = [str(x) for x in (self.state.get("picked_augments") or ()) if str(x).strip()]
        if aid:
            if aid in cur:
                cur.remove(aid)
            else:
                cur.append(aid)
        res = self.set_picked_augments(cur)
        if isinstance(self.state.get("live_stats"), dict):
            self.update_live_stats(self.state.get("live_stats"))
        return res

    def reconcile_picked_augments(self, confirmed_ids: list[str], *, source: str = "tab_scoreboard") -> bool:
        """双重巩固校正：根据 Tab 记分板 3×2 海克斯图标实测结果校正本局已选海克斯，自动修复误记与重复记录。"""
        clean: list[str] = []
        for x in confirmed_ids or ():
            sx = str(x or "").strip()
            if sx and sx not in clean:
                clean.append(sx)
        if not clean:
            return False
        with self._lock:
            cur = [str(x) for x in (self.state.get("picked_augments") or ()) if str(x).strip()]
            history = list(self.state.get("offer_history") or ())
            if cur == clean:
                for h in history:
                    if isinstance(h, dict) and h.get("picked") in clean:
                        h["confirmed"] = True
                return False
            replaced = list(clean)
            if len(cur) > len(clean):
                # 保留尚未在 Tab 识别到的额外轮次记录（排除与 Tab 已确认卡属于同一轮候选池的误记卡）
                confirmed_round_pools: set[str] = set()
                for h in history:
                    if not isinstance(h, dict):
                        continue
                    cands = {str(c) for c in (h.get("candidates") or ()) if c}
                    if cands & set(clean):
                        confirmed_round_pools |= cands
                for old_id in cur:
                    if old_id not in replaced and old_id not in confirmed_round_pools:
                        replaced.append(old_id)
            if replaced == cur:
                return False
            self.state["picked_augments"] = replaced
            for h in history:
                if not isinstance(h, dict):
                    continue
                cands = {str(c) for c in (h.get("candidates") or ()) if c}
                matched = [cid for cid in replaced if cid in cands]
                if matched:
                    h["picked"] = matched[0]
                    h["confirmed"] = True
            self.state["offer_history"] = history
            self._shop_memo = None
            self._panel_cache = (None, None)
            aug_map = getattr(self.store, "augments", None) or {}
            before_names = [((aug_map.get(x) or {}).get("name") or x) for x in cur]
            after_names = [((aug_map.get(x) or {}).get("name") or x) for x in replaced]
            log.info("海克斯双重巩固校正（%s）：%s → %s", source, before_names, after_names)
        if isinstance(self.state.get("live_stats"), dict):
            self.update_live_stats(self.state.get("live_stats"))
        return True

    def shop_recommendations(
        self,
        hero_id: str | None = None,
        enemies: list[str] | dict | None = None,
        owned_items: list[str] | set[str] | None = None,
        route_index: int | None = None,
    ) -> dict | None:
        """合并商店单件统计、前三件顺序、已购装备进度与敌方阵容规则推荐。"""
        with getattr(self.store, "_lock", nullcontext()):
            hid = self.store.resolve_hero(hero_id) if hero_id else self.state.get("hero_id")
            if not hid or not hasattr(self.store, "shop_item_stats"):
                return None
            r_idx = self.state.get("build_route_index", 0) if route_index is None else int(route_index)
            r_items = self.state.get("build_route_items") if route_index is None else None
            try:
                stats = self.store.shop_item_stats(hid, route_index=r_idx, route_items=r_items)
            except TypeError:
                try:
                    stats = self.store.shop_item_stats(hid, route_index=r_idx)
                except TypeError:
                    stats = self.store.shop_item_stats(hid)
            if not stats:
                return None
            if enemies is None:
                enemy_obj = self.state.get("enemies")
            elif isinstance(enemies, dict):
                enemy_obj = enemies
            else:
                enemy_obj = item_rules.enemy_profile(self.store, enemies, source="manual")
            if owned_items is None:
                inv_state = self.state.get("inventory") or {}
                live_owned = (self.state.get("live_stats") or {}).get("owned_items") or ()
                owned_items = list(dict.fromkeys([*(inv_state.get("confirmed") or ()), *live_owned]))
            else:
                live_owned = (self.state.get("live_stats") or {}).get("owned_items") or ()
                if live_owned:
                    owned_items = list(dict.fromkeys([*owned_items, *live_owned]))
            from .data.public import expand_owned_items
            owned = expand_owned_items(owned_items)
            raw_skipped = list(self.state.get("skipped_items") or ())
            skipped = expand_owned_items(raw_skipped)
            excluded = owned | skipped
            hero_obj = (self.store.heroes or {}).get(hid) or {}
            enemy_rules_on = getattr(self.settings, "enemy_rules", True)
            global_shield = bool(self.state.get("global_shield_encounter"))
            rules = (
                item_rules.recommend_rule_items(
                    stats,
                    enemy_obj,
                    hero_roles=hero_obj.get("roles") or [],
                    hero_id=hid,
                    owned_items=excluded,
                    global_shield=global_shield,
                )
                if enemy_rules_on and (enemy_obj or global_shield)
                else []
            )
            counter_tips = (
                item_rules.recommend_counter_tips(
                    enemy_obj,
                    hero_roles=hero_obj.get("roles") or [],
                    owned_items=excluded,
                )
                if enemy_rules_on and enemy_obj
                else []
            )
            picked_augs = list(self.state.get("picked_augments") or ())
            augment_synergies = item_rules.recommend_augment_synergy_items(
                stats,
                picked_augs,
                owned_items=owned,
                skipped_items=skipped,
            )
            complete_ids = self._complete_item_ids()
            owned_complete = sum(1 for x in (owned_items or ()) if str(x) in complete_ids)
            # 同步接入上游统计表 hero_augment_items.json（如 3081 命运之武器 → 风暴狂涌等）
            if picked_augs and hasattr(self.store, "augment_items"):
                syn_seen = {str(s["item_id"]) for s in augment_synergies}
                augs_dict = getattr(self.store, "augments", None) or {}
                stat_syns: list[dict] = []
                for aid in picked_augs:
                    aid_s = str(aid)
                    hint = self.store.augment_items(hid, aid_s)
                    if not isinstance(hint, dict):
                        continue
                    aug_name = str((augs_dict.get(aid_s) or {}).get("name") or hint.get("title") or aid_s)
                    badge_lbl = "命运武器" if aid_s == "3081" else (aug_name[:4] if aug_name else "海克斯联动")
                    first_for_aug = True
                    for row_it in (hint.get("items") or ())[:3]:
                        iid = str(row_it.get("item") or row_it.get("item_id") or "")
                        if not iid or iid in excluded or iid in syn_seen:
                            continue
                        syn_seen.add(iid)
                        # 3081 命运之武器强化首件传说装备：未完成首件成装前，将最高胜率联动首件提权为第一推荐
                        promote_first = bool(aid_s == "3081" and owned_complete == 0 and first_for_aug)
                        first_for_aug = False
                        stat_syns.append({
                            "item_id": iid,
                            "name": row_it.get("name") or iid,
                            "icon": row_it.get("icon"),
                            "source": "rule",
                            "disclaimer": "海克斯联动 · 统计推荐",
                            "rule_id": f"augment_stat_{aid_s}",
                            "badge_label": badge_lbl,
                            "rule_reason": f"{aug_name}：该海克斯高胜率联动首件" if aid_s == "3081" else f"{aug_name}：该海克斯高胜率联动装备",
                            "priority_override": promote_first,
                            "base_pick": row_it.get("pick"),
                            "base_win": row_it.get("win"),
                            "base_games": row_it.get("games"),
                            "low_sample": bool(row_it.get("low_sample")),
                        })
                if stat_syns:
                    augment_synergies = stat_syns + augment_synergies
            rule_map = {r["item_id"]: r for r in rules}
            syn_map = {s["item_id"]: s for s in augment_synergies}
            live_stats = self.state.get("live_stats")
            item_crit_warn = live_stats_advisor.crit_overflow_warning(
                live_stats, picked_augments=picked_augs, added_crit=0.25,
            )
            items_out = []
            seen_out: set[str] = set()
            next_recommended_id = None
            for it in stats["items"]:
                iid = str(it["item_id"])
                seen_out.add(iid)
                is_owned = iid in owned
                is_skipped = iid in skipped
                syn_hit = syn_map.get(iid)
                rule_hit = syn_hit or rule_map.get(iid)
                crit_over = bool(item_crit_warn and not is_owned and live_stats_advisor.is_crit_item(it))
                row = {
                    **it,
                    "owned": is_owned,
                    "skipped": is_skipped,
                    "source": "rule" if rule_hit else "stats",
                    "rule_id": rule_hit.get("rule_id") if rule_hit else None,
                    "badge_label": rule_hit.get("badge_label") if rule_hit else None,
                    "rule_reason": rule_hit["rule_reason"] if rule_hit else None,
                    "disclaimer": rule_hit["disclaimer"] if rule_hit else None,
                    "crit_overflow": crit_over,
                    "crit_warning": item_crit_warn["short_badge"] if crit_over else None,
                }
                if next_recommended_id is None and not is_owned and not is_skipped and it.get("order") is not None:
                    next_recommended_id = iid
                items_out.append(row)
            # 强绑定海克斯联动装备（如 1152 钢化你心 -> 3084 心之钢 / 1996 升级耀光）若不在英雄默认统计池里，也注入 items_out
            for syn in augment_synergies:
                siid = str(syn["item_id"])
                if siid not in seen_out and siid not in owned and siid not in skipped:
                    seen_out.add(siid)
                    items_out.insert(0, {
                        "item_id": siid,
                        "name": syn.get("name") or siid,
                        "icon": syn.get("icon"),
                        "category": "complete_equipment",
                        "order": None,
                        "win": syn.get("base_win"),
                        "pick": syn.get("base_pick"),
                        "games": syn.get("base_games"),
                        "low_sample": False,
                        "owned": False,
                        "skipped": False,
                        "source": "rule",
                        "rule_id": syn.get("rule_id"),
                        "badge_label": syn.get("badge_label"),
                        "rule_reason": syn.get("rule_reason"),
                        "disclaimer": syn.get("disclaimer"),
                        "crit_overflow": False,
                        "crit_warning": None,
                    })
            # 专精针对装（如 6695 巨蛇之牙 / 6609 链锯剑 / 3033 凡性 / 3165 鬼书 / 3075 反甲）若不在英雄常规池里，同样注入以供商店高亮
            for r_it in rules:
                riid = str(r_it["item_id"])
                if riid not in seen_out and riid not in owned and riid not in skipped:
                    seen_out.add(riid)
                    items_out.append({
                        "item_id": riid,
                        "name": r_it.get("name") or riid,
                        "icon": r_it.get("icon"),
                        "category": "complete_equipment",
                        "order": None,
                        "win": r_it.get("base_win"),
                        "pick": r_it.get("base_pick"),
                        "games": r_it.get("base_games"),
                        "low_sample": False,
                        "owned": False,
                        "skipped": False,
                        "source": "rule",
                        "rule_id": r_it.get("rule_id"),
                        "badge_label": r_it.get("badge_label"),
                        "rule_reason": r_it.get("rule_reason"),
                        "disclaimer": r_it.get("disclaimer"),
                        "crit_overflow": False,
                        "crit_warning": None,
                    })

            # 1) 装备联动海克斯优先提权：拿到「钢化你心」等强联动海克斯时，直接优先推荐对应核心装
            syn_priority = next(
                (str(s["item_id"]) for s in augment_synergies if s.get("priority_override") and str(s["item_id"]) not in excluded),
                None,
            )
            if syn_priority:
                next_recommended_id = syn_priority
            else:
                # 2) 阶段门控敌方针对：已出 >= 2 件完整成装时，允许高优先级敌方防装/穿透装超过第 3 件默认装
                complete_ids = self._complete_item_ids()
                owned_complete = sum(1 for x in (owned_items or ()) if str(x) in complete_ids)
                if owned_complete >= 2 and rules:
                    rule_pick = next((str(r["item_id"]) for r in rules if str(r["item_id"]) not in excluded), None)
                    if rule_pick:
                        next_recommended_id = rule_pick

            if next_recommended_id is None:
                first_unowned = next(
                    (x["item_id"] for x in items_out if not x["owned"] and not x.get("skipped") and not x["low_sample"]),
                    None,
                )
                next_recommended_id = first_unowned
            next_row = next((x for x in items_out if x["item_id"] == next_recommended_id), None)
            next_order = (next_row or {}).get("order")
            starter_ids = [str(x) for x in (stats.get("start_items") or ())]
            if not owned:
                build_stage, stage_label = "start", "出门阶段"
            elif next_order == 1:
                build_stage, stage_label = "core_1", "首件合成"
            elif next_order == 2:
                build_stage, stage_label = "core_2", "二件合成"
            elif next_order == 3:
                build_stage, stage_label = "core_3", "三件合成"
            else:
                build_stage, stage_label = "late", "后期补强"
            raw_comps = ((stats.get("components") or {}).get(str(next_recommended_id)) or ()) if next_recommended_id else ()
            if not raw_comps and next_recommended_id and hasattr(self.store, "item_components"):
                raw_comps = self.store.item_components(str(next_recommended_id))
            next_name = (next_row or {}).get("name")
            next_components = [
                {
                    "item_id": str(c["item_id"]),
                    "name": c.get("name") or str(c["item_id"]),
                    "price": c.get("price"),
                    "builds_into": str(next_recommended_id),
                    "builds_into_name": next_name,
                }
                for c in raw_comps
                if str(c["item_id"]) not in owned
            ]
            return {
                "hero_id": hid,
                "band_label": stats["band_label"],
                "total_games": stats["total_games"],
                "base_win": stats["base_win"],
                "core_order": stats["core_order"],
                "core_builds": stats["core_builds"],
                "active_route_index": int(stats.get("active_route_index") or 0),
                "owned_items": sorted(owned),
                "skipped_items": sorted(raw_skipped),
                "picked_augments": picked_augs,
                "next_recommended_id": next_recommended_id,
                "build_stage": build_stage,
                "stage_label": stage_label,
                "starter_ids": starter_ids,
                "next_components": next_components,
                "items": items_out,
                "rule_adjustments": rules,
                "counter_tips": counter_tips,
                "augment_synergies": augment_synergies,
                "enemies": enemy_obj,
            }

    def hero_panel(self, hero_key) -> dict | None:
        # Qt 定时刷新调用这里：资料缺失/过期也只读缓存和内置数据。
        # 玩家模式只用已验证快照；资料联网更新统一由数据线程完成。
        with getattr(self.store, "_lock", nullcontext()):
            hid = self.store.resolve_hero(hero_key)
            official = getattr(self.store, "official", None)
            snapshot = official.snapshot if official is not None else None
            dataset = getattr(self.store, "dataset", None)
            rarity_rules = cloud.get()["augments"]["rarity_fix"]
            enemies = self.state.get("enemies")
            enemy_rules_on = getattr(self.settings, "enemy_rules", True)
            enemy_key = (
                tuple(
                    (h["hero_id"], bool(h.get("fed")), h.get("item_bias"), tuple(h.get("items") or ()))
                    for h in (enemies.get("heroes") or [])
                )
                if isinstance(enemies, dict)
                else (),
                tuple(self.state.get("allies") or ()),
                enemy_rules_on,
            )
            patch_meta = self.store.patch_notes_meta() if hasattr(self.store, "patch_notes_meta") else {}
            patch_key = (patch_meta.get("patch"), patch_meta.get("published_at"), patch_meta.get("stats_lag"))
            if (self._panel_cache[0] == hid and self._panel_cache[1]
                    and getattr(self, "_panel_snapshot", None) is snapshot
                    and getattr(self, "_panel_dataset", None) is dataset
                    and getattr(self, "_panel_rarity_rules", None) == rarity_rules
                    and getattr(self, "_panel_enemy_key", None) == enemy_key
                    and getattr(self, "_panel_patch_key", None) == patch_key):
                return self._panel_cache[1]
            p = hero_panel(
                self.store,
                hid,
                self.settings.smoothing_games,
                allow_network=False,
                enemies=enemies,
                enemy_rules=enemy_rules_on,
            ) if hid else None
            self._panel_cache = (hid, p)
            self._panel_snapshot = snapshot
            self._panel_dataset = dataset
            self._panel_rarity_rules = rarity_rules
            self._panel_enemy_key = enemy_key
            self._panel_patch_key = patch_key
        return p

    # ---------- 数据 ----------

    def _data_loop(self) -> None:
        self._warm_up()
        while not self._stop.is_set():
            self._data_wake.clear()
            try:
                self.store.refresh()
                if getattr(self.store, "official", None) is not None and getattr(self.settings, "check_data_updates", True):
                    self.store.refresh_patch_notes()
                self._load_icons()
                self._panel_cache = (None, None)
                self._reevaluate()
            except Exception:
                log.exception("数据刷新异常")
            try:
                every = cloud.data_minutes() * 60 * random.uniform(0.9, 1.1)  # 每台电脑错开，免得新数据一发大家同时下载
            except Exception:  # 云控出什么怪值都不能让数据线程退出
                log.exception("读云控的数据检查间隔失败，按 6 小时")
                every = 6 * 3600.0
            if hasattr(self.store, "sync_every_s"):
                self.store.sync_every_s = every
            wait_s = max(600.0, min(self.settings.refresh_hours * 3600 / 4, every / 2))
            official = getattr(self.store, "official", None)
            if official is not None:
                due = official.seconds_until_check()
                if due is not None:
                    wait_s = max(1.0, min(wait_s, due))
            self._data_wake.wait(wait_s)

    def _warm_up(self) -> None:
        """启动时先用本地缓存加载头像库、预热 OCR，第一次进选人界面不用等网络和模型加载。"""
        try:
            self._load_icons(download=False)
            import numpy as np
            from .vision.ocr import OCR
            import cv2
            sample = np.full((64, 256, 3), 255, np.uint8)
            cv2.putText(sample, "LolHex 123", (8, 44), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
            OCR.get().recognize(sample)  # 首次推理最慢，识别和检测都先各跑一次
            OCR.get().detect(sample)
        except Exception:
            log.exception("预热失败")

    def _augment_matcher(self) -> NameMatcher:
        return augment_matcher(self.store, self.settings)

    def _sync_augment_tables(self, det) -> None:
        """云控与官方资料变化在识别线程下一轮生效，避免在一次 OCR 中途混用名字表。"""
        augments = self.store.augments
        revision = (augments, cloud.get()["augments"], self.settings.game_lang, self.settings.match_threshold)
        previous = getattr(self, "_augment_tables_revision", None)
        if previous is None or previous[0] is not augments or previous[1:] != revision[1:]:
            det.set_matcher(self._augment_matcher())
            det.rarities = {aid: row.get("rarity") for aid, row in augments.items()}
            self._augment_tables_revision = revision
            self._panel_cache = (None, None)
            self._reevaluate()

    def _hero_matcher(self) -> NameMatcher:
        heroes = self.store.heroes
        cached = getattr(self, "_hm", None)
        if cached and cached[0] is heroes:
            return cached[1]
        m = self._build_hero_matcher()
        self._hm = (heroes, m)
        return m

    def _build_hero_matcher(self) -> NameMatcher:
        names: dict[str, str | list[str]] = {}
        foreign = i18n.hero_names(self.settings.game_lang)
        tw = {} if foreign else i18n.chinese_extra_hero_names()  # 繁中（台服等）+ 马来西亚服简中
        for hid, h in self.store.heroes.items():
            if foreign:  # 外服：只认那种语言的名字和称号（选人界面写的是名字，开局卡片可能是称号）
                names[hid] = foreign.get(hid) or []
                continue
            names[hid] = h.get("name") or ""
            names[hid + "#nick"] = h.get("nick") or ""
            names[hid + "#full"] = f"{h.get('nick', '')} {h.get('name', '')}"
            names[hid + "#tw"] = tw.get(hid) or []  # 繁中（台服等）、马来西亚服简中
        return NameMatcher(names, 86.0)

    def _load_icons(self, download: bool = True) -> None:
        from .vision.champselect import Memo
        from .vision.portraits import IconBank, client_icons, ensure_icons
        folder = self.home / "data" / "icons"
        heroes = self.store.heroes
        if not heroes:
            return
        managed = getattr(self.store, "official", None) is not None
        new = ensure_icons(folder, heroes) if download and not managed else 0
        if new or self._icon_bank is None:
            bank = IconBank.from_dir(folder, heroes, client_icons())
            if len(bank):
                self._icon_bank = bank
                self._cs_memo = Memo()  # 头像库变了，缓存的识别结果作废
                log.info("英雄头像库：%d 个", len(bank))

    def hero_brief(self, hid: str) -> dict:
        """选人界面标注用：国服胜率、按胜率的排名，以及由排名换算的评级。
        腾讯英雄榜自带的排名掺了出场率，这里只按胜率排。"""
        ranks = self.store.ranks.get("heroes") or {}
        cached = getattr(self, "_win_rank", None)
        if not cached or cached[0] is not ranks:
            order = sorted((k for k, v in ranks.items() if v.get("win") is not None),
                           key=lambda k: -ranks[k]["win"])
            cached = (ranks, {k: i + 1 for i, k in enumerate(order)})
            self._win_rank = cached
        pos = cached[1]
        h = self.store.heroes.get(hid) or {}
        rank, total = pos.get(hid), len(pos) or None
        return {"hero_id": hid, "name": h.get("name"), "nick": h.get("nick"),
                "win": (ranks.get(hid) or {}).get("win"), "rank": rank, "total": total,
                "grade": rank_grade(rank, total)}

    def hero_tier_list(self) -> list[dict]:
        """全英雄胜率排行表（离线读取当前分段的 ranks.heroes，供「英雄排行」页直接渲染与筛选）。"""
        with getattr(self.store, "_lock", nullcontext()):
            ranks = (getattr(self.store, "ranks", None) or {}).get("heroes") or {}
            heroes = getattr(self.store, "heroes", None) or {}
            order = sorted((k for k, v in ranks.items() if v.get("win") is not None),
                           key=lambda k: -float(ranks[k]["win"]))
            pos = {k: i + 1 for i, k in enumerate(order)}
            total = len(pos) or None
            rows: list[dict] = []
            for hid, h in heroes.items():
                r = ranks.get(hid) or {}
                rk = pos.get(hid)
                rows.append({
                    "id": str(hid),
                    "name": str(h.get("name") or hid),
                    "nick": str(h.get("nick") or ""),
                    "roles": list(h.get("roles") or []),
                    "keywords": str(h.get("keywords") or "").lower(),
                    "win": r.get("win"),
                    "pick": r.get("pick"),
                    "games": r.get("games"),
                    "rank": rk,
                    "total": total,
                    "grade": rank_grade(rk, total),
                })
            rows.sort(key=lambda x: (x["rank"] if x["rank"] is not None else 9999, -(x["win"] or 0.0), x["name"]))
            return rows

    def _prefetch_hero(self, hid: str) -> None:
        self.store.hero(hid)
        self._panel_cache = (None, None)
        self._reevaluate()

    # ---------- 窗口状态与英雄识别 ----------

    def _observer_loop(self) -> None:
        while not self._stop.is_set():
            interval = 3.0
            try:
                interval = self._observe_once()
            except Exception:
                log.exception("状态读取异常")
            self._stop.wait(interval)

    def _observe_once(self) -> float:
        game = win.find_game_window()
        client = win.find_client_window()
        prev = self.state["phase"]
        phase = "ingame" if game else ("client" if client else None)
        self._set(phase=phase, game_window=bool(game), client_window=bool(client))

        if prev == "ingame" and phase != "ingame":
            self._on_game_end()
        if phase != "client" and self.state["champ_select"]:
            if phase == "ingame":
                cs_obj = self.state.get("champ_select") or {}
                if not self.state.get("allies"):
                    cs_team = [
                        str(s["hero_id"])
                        for s in (cs_obj.get("team") or ())
                        if isinstance(s, dict) and s.get("hero_id")
                    ]
                    if not cs_team:
                        cs_team = list(getattr(self, "_last_cs_allies", None) or ())
                    if cs_team:
                        self._set(allies=cs_team[:5])
                if cs_obj.get("teammates") and not self.state.get("match_teammates"):
                    self._set(match_teammates=list(cs_obj["teammates"]))
            self._set(champ_select=None)
        elif phase == "ingame" and not self.state.get("allies") and getattr(self, "_last_cs_allies", None):
            self._set(allies=list(self._last_cs_allies[:5]))

        if phase == "ingame":
            self._poll_live_client_once()
            return 2.0
        if phase == "client" and win.is_foreground(client):
            self._champ_select_scan(client)
            self._schedule_lcu_poll(in_champ_select=bool(self.state.get("champ_select")))
            # 画面没变的位置直接复用上次结果，所以可以扫得很勤
            return (0.5 if self.state["champ_select"] else 1.0) * self.settings.speed_factor
        if phase == "client":
            self._schedule_lcu_poll(in_champ_select=bool(self.state.get("champ_select")))
            return 1.0  # 客户端切到后台：只查窗口不截图，切回来 1 秒内恢复
        return 3.0

    def _set_hero_auto(self, hid: str, source: str) -> None:
        if self.state["hero_id"] != hid:
            self._set(hero_id=hid, hero_source=source, build_route_index=0, build_route_items=None)
            threading.Thread(target=self._prefetch_hero, args=(hid,), daemon=True).start()
            self._reevaluate()

    def _champ_select_scan(self, hwnd: int) -> None:
        """截取客户端窗口：头像比对认出预选栏/我方英雄，OCR 认出自己的英雄名。
        只读屏幕像素，不读客户端进程。"""
        rect = win.client_rect(hwnd)
        if not rect:
            return
        from .vision import capture
        img = capture.grab(rect)
        if capture.is_blank(img):
            return
        t0 = time.monotonic()
        cs = self.analyze_champ_select(img, (rect.left, rect.top))
        dt = time.monotonic() - t0
        if dt > 0.8:
            log.info("选英雄：这次识别用了 %.1f 秒", dt)
        self._apply_champ_select(cs, img)

    CS_NEW_AFTER = 8.0   # 扫描确认离开选英雄界面超过这么多秒再进来，算新的一把（中途偶尔一次没认出界面不算）
    CS_NEW_GAP = 90.0    # 这么久完全没看到选英雄界面（切到别的窗口、排队）再看到，也算新的一把：大乱斗选英雄不会这么长

    def _apply_champ_select(self, cs, img=None) -> None:
        now = time.monotonic()
        if cs is False:
            if self._cs_gone_since is None and self._cs_last_seen:
                self._cs_gone_since = now
            # 同一画面也可能是选人结束、游戏窗口还没出现；仅凭离开选人不能判定秒退。
            # 先保留身份，下一次进入选人时再判新局；实际对局结束仍由 _on_game_end 清理。
        else:
            left = self._cs_gone_since is not None and now - self._cs_gone_since > self.CS_NEW_AFTER
            gap = self._cs_last_seen and now - self._cs_last_seen > self.CS_NEW_GAP
            if (left or gap) and (self.state["hero_id"] or self._manual_hero):
                # 新的一把：清掉上一把的英雄。只在对局结束时清的话，选英雄阶段有人秒退（没进游戏），
                # 下一把在认出新英雄之前一直挂着上一把的（GitHub 玩家反馈，10-21）。
                # 选英雄时切到浏览器、主窗口去手动选英雄，客户端不在前台不扫描，不能当成离开（复核 10-22）
                log.info("选英雄：新的一把，清掉上一把的英雄")
                self._clear_selection()
            self._cs_last_seen, self._cs_gone_since = now, None
        if isinstance(cs, dict):
            prev_mates = list(((self.state.get("champ_select") or {}).get("teammates") or ()))
            cur_mates = list(cs.get("teammates") or ())
            lcu_prev = [m for m in prev_mates if isinstance(m, dict) and m.get("source") == "lcu_readonly"]
            if lcu_prev:
                merged = self._merge_teammate_entries(cur_mates, lcu_prev)
                cs = {**cs, "teammates": self._notebook().enrich(merged)}
            if cs.get("teammates"):
                self._set(match_teammates=list(cs["teammates"]))
        self._set(champ_select=cs or None)
        if cs is False:  # 不在选英雄界面
            return
        if isinstance(cs, dict) and cs.get("team"):
            cs_team = [str(s["hero_id"]) for s in cs["team"] if isinstance(s, dict) and s.get("hero_id")]
            if cs_team:
                self._last_cs_allies = cs_team[:5]
        if self._manual_hero:
            return
        if cs and cs.get("mine"):
            self._set_hero_auto(cs["mine"], "ocr")
            self._set(hero_candidates=[])
        elif not cs and self._icon_bank is None and img is not None:
            self._champ_select_ocr(img)  # 头像库还没下载好时，退回整屏文字识别

    def analyze_champ_select(self, img, origin: tuple[int, int] = (0, 0)):
        """客户端截图 → 标注数据 {"bench", "team", "mine", "cards"?}；
        不在选英雄界面返回 False，在界面但什么都没认出返回 None。"""
        from .vision import champselect
        from .vision.ocr import OCR
        ocr = OCR.get()
        if self._cs_memo is None:
            self._cs_memo = champselect.Memo()
        memo = self._cs_memo
        lang = self.settings.game_lang
        self._cs_tick = getattr(self, "_cs_tick", 0) + 1
        in_cs = self._try_texts(i18n.ui_texts("bench", lang),
                                lambda t: champselect.is_champ_select(img, ocr.recognize, memo, t))
        # 开局选卡时顶部预选栏被盖住、没有"可用"两个字，所以卡片按"选择你的英雄"单独判断，
        # 否则要等点完卡、回到正常选人界面才有标注
        cards = self._try_texts(i18n.ui_texts("pick", lang), lambda t: champselect.read_cards(
            img, ocr.recognize, ocr.detect, self._hero_by_name, origin, memo, t))
        self._drop_gone_cards(cards)
        got = None
        if not in_cs and not cards and lang != "zh_CN" and self._icon_bank is not None:
            # 外服的字放在哪还没有实机截图核对过：读不到时看预选栏，认出 3 个以上英雄头像也算在选英雄界面
            got = champselect.read(img, self._icon_bank, origin, self._read_hero_name, memo)
            in_cs = len(got["bench"]) >= 3
        if not in_cs and not cards:
            return False  # 大厅、房间、商城等界面：不标注、不识别
        cs = None
        if in_cs and self._icon_bank is not None:
            got = got or champselect.read(img, self._icon_bank, origin, self._read_hero_name, memo)
            if got["bench"] or got["team"]:
                cs = {k: [{**s, **self.hero_brief(s["hero_id"])} for s in got[k]] for k in ("bench", "team")}
                cs["mine"] = got["mine"]
                comp = team_comp.analyze_team_comp(
                    getattr(self, "store", None),
                    [s["hero_id"] for s in got.get("team") or ()],
                    [s["hero_id"] for s in got.get("bench") or ()],
                    brief_fn=self.hero_brief,
                    card_ids=[c["hero_id"] for c in (cards or ())],
                )
                if comp:
                    cs["team_comp"] = comp
        if cards:
            cs = cs or {"bench": [], "team": [], "mine": None}
            cs["cards"] = [{**c, **self.hero_brief(c["hero_id"])} for c in cards]
            if not cs.get("team_comp") and cs.get("team"):
                comp = team_comp.analyze_team_comp(
                    getattr(self, "store", None),
                    [s["hero_id"] for s in cs.get("team") or ()],
                    [s["hero_id"] for s in cs.get("bench") or ()],
                    brief_fn=self.hero_brief,
                    card_ids=[c["hero_id"] for c in cards],
                )
                if comp:
                    cs["team_comp"] = comp
        if cs is not None and in_cs and getattr(self.settings, "teammate_ocr", True) and callable(getattr(ocr, "detect", None)):
            mates, m_status = self.scan_teammates(img, detect=ocr.detect, memo=memo)
            cs["teammates"] = mates
            cs["teammates_status"] = m_status
        return cs

    def _drop_gone_cards(self, cards) -> None:
        """选完英雄卡、卡片没了：先把卡下面的胜率撤掉。后面还要认预选栏和我方 5 个英雄，
        画面刚变缓存全失效，要 1–2 秒；以前等这一轮认完才更新，剩下那张卡的胜率就多挂这么久。
        选英雄状态本身留着（只去掉 cards），主浮窗不会因此收起。"""
        if cards or not cloud.feature("cards_drop_early"):
            return
        with self._lock:
            cs = self.state.get("champ_select")
            if cs and cs.get("cards"):
                self.state["champ_select"] = {k: v for k, v in cs.items() if k != "cards"}

    def _try_texts(self, texts: list[str], fn):
        """界面上的字有几种写法时（中文：简体、繁中）挨个试。上次认到的那种先试，简体每次都试；
        别的写法每 4 次才试一次，国服玩家在大厅里几乎不多花时间。"""
        pref = getattr(self, "_cs_pref", {})
        self._cs_pref = pref
        first = pref.get(texts[0], texts[0])
        got = None
        for i, t in enumerate([first] + [t for t in texts if t != first]):
            if i and t != texts[0] and self._cs_tick % 4:
                continue
            if got := fn(t):
                pref[texts[0]] = t
                return got
        return got

    def _read_hero_name(self, crop) -> str | None:
        from .vision.ocr import OCR
        txt, sc = OCR.get().recognize(crop)
        return self._hero_by_name(txt) if sc >= 0.6 else None

    def _resolve_loading_hero_text(self, txt: str) -> str | None:
        """解析加载页卡片上的英雄/皮肤名（如「暴走萝莉」「造物主维克托」「源计划：林易」「陆地王者4WD 布里茨」）。"""
        s = (txt or "").strip()
        if not s:
            return None
        heroes = getattr(self.store, "heroes", None) or {}
        cache = getattr(self, "_loading_name_tables", None)
        if not cache or cache[0] is not heroes:
            by_name = {str(h["name"]): str(hid) for hid, h in heroes.items() if h.get("name")}
            by_nick = {str(h["nick"]): str(hid) for hid, h in heroes.items() if h.get("nick")}
            names_2plus = sorted(((k, v) for k, v in by_name.items() if len(k) >= 2), key=lambda kv: -len(kv[0]))
            nicks_2plus = sorted(((k, v) for k, v in by_nick.items() if len(k) >= 2), key=lambda kv: -len(kv[0]))
            names_1 = [(k, v) for k, v in by_name.items() if len(k) == 1]
            cache = (heroes, by_name, by_nick, names_2plus, nicks_2plus, names_1)
            self._loading_name_tables = cache
        _, by_name, by_nick, names_2plus, nicks_2plus, names_1 = cache

        # 1) 全串精确命中英雄名或默认皮肤称号（如「暴走萝莉」→ 金克丝，「异画师」→ 彗）
        if s in by_name:
            return by_name[s]
        if s in by_nick:
            return by_nick[s]

        # 2) 按空白切分，末段精确命中（如「陆地王者4WD 布里茨」「源计划：林 易」）
        parts = s.split()
        if len(parts) >= 2:
            last = parts[-1]
            if last in by_name:
                return by_name[last]
            if last in by_nick:
                return by_nick[last]

        # 3) 去空格后做最长英雄名 / 称号后缀匹配（兼容 OCR 省略皮肤与英雄名间空格，如「造物主维克托」「十五周年纪念希维尔」）
        compact = "".join(parts)
        for nm, hid in names_2plus:
            if compact.endswith(nm):
                return hid
        for nk, hid in nicks_2plus:
            if compact.endswith(nk):
                return hid

        # 4) 单字英雄名后缀匹配（仅在前面有皮肤前缀且未命中 2 字以上英雄名时，如「源计划：林易」→ 易）
        if len(compact) >= 3:
            for nm, hid in names_1:
                if compact.endswith(nm):
                    return hid

        # 5) 模糊匹配兜底（末段优先，其次整串）
        if len(parts) >= 2 and len(parts[-1]) >= 2:
            hid = self._hero_by_name(parts[-1])
            if hid:
                return hid
        return self._hero_by_name(s)

    def _read_loading_hero_name(self, crop) -> tuple[str, float] | None:
        """加载页单槽位英雄/皮肤名称 OCR：跳过纯色/无文字纹理，返回 (hero_id, confidence)。"""
        if crop is None or getattr(crop, "size", 0) == 0:
            return None
        try:
            if float(crop.std()) < 8.0:
                return None
            from .vision.ocr import OCR
            txt, sc = OCR.get().recognize(crop)
            if sc < 0.6:
                return None
            hid = self._resolve_loading_hero_text(txt)
            return (hid, float(sc)) if hid else None
        except Exception:
            log.debug("加载页名称 OCR 兜底跳过", exc_info=True)
            return None

    def _hero_by_name(self, txt: str) -> str | None:
        if not txt:
            return None
        key, _ = self._hero_matcher().match(txt)
        return key.split("#")[0] if key else None

    def _champ_select_ocr(self, img) -> None:
        from .vision.detector import _resize
        from .vision.ocr import OCR
        scale = min(1.0, 1600 / max(1, img.shape[1]))
        m = self._hero_matcher()
        found = []
        for ln in OCR.get().detect(_resize(img, scale)):
            if len(normalize(ln.text)) < 2:  # 整屏什么字都有：单独一个字（聊天、名字里的）不当英雄名，「慎」「劫」靠头像认
                continue
            key, sc = m.match(ln.text)
            if key:
                found.append((key.split("#")[0], sc, ln.h))
        mine, cands = pick_my_hero(found)
        if mine:
            self._set_hero_auto(mine, "ocr")
            self._set(hero_candidates=[c for c in cands if c != mine])
        elif cands:
            self._set(hero_candidates=cands)

    def _clear_selection(self) -> None:
        with self._lock:
            self._scan_epoch = getattr(self, "_scan_epoch", 0) + 1
            self._manual_hero = False
            self._last_eval_log = None
            self._evaluation_revision += 1
            self._panel_cache = (None, None)
            if getattr(self, "_teammate_tracker", None) is not None:
                self._teammate_tracker.reset()
            self._match_session_id = getattr(self, "_match_session_id", 1) + 1
            if getattr(self, "_teammate_notebook", None) is not None:
                self._teammate_notebook.new_session(self._match_session_id)
            if getattr(self, "_teammate_failures", None) is not None:
                self._teammate_failures.clear()
            if getattr(self, "_loading_tracker", None) is not None:
                self._loading_tracker.reset()
            if getattr(self, "_scoreboard_tracker", None) is not None:
                self._scoreboard_tracker.reset()
            if getattr(self, "_inventory_tracker", None) is not None:
                self._inventory_tracker.reset()
            if getattr(self, "_enemy_roster", None) is not None:
                self._enemy_roster.reset()
            self._shop_memo = None
            self._shop_anchor_fp = None
            self._last_offer_cursor_col = None
            self._last_offer_cursor_at = 0.0
            self._last_cs_allies = []
            if getattr(self, "_shop_view_cache", None) is not None:
                self._shop_view_cache.reset()
            self.state.update(hero_id=None, hero_source=None, hero_candidates=[],
                              offer=None, evaluation=None,
                              allies=[], enemies=None, scoreboard=None,
                              match_teammates=[],
                              inventory=empty_inventory_state(),
                              shop=None, picked_augments=[], last_offer_slots=[], offer_history=[], skipped_items=[],
                              shop_recommend_paused=False,
                              global_shield_encounter=False,
                              live_stats=None, stat_advice=None)

    def _live_reader(self) -> live_client.LiveClientReader:
        reader = getattr(self, "_live_client_reader", None)
        if reader is None:
            reader = live_client.LiveClientReader(timeout=0.6, fail_backoff_s=2.5)
            self._live_client_reader = reader
        return reader

    def update_live_stats(self, data: dict | None) -> dict | None:
        """更新本机 2999 实时面板属性并立即重算 750g 属性建议与暴击溢出预警。"""
        if not isinstance(data, dict):
            self._set(live_stats=None, stat_advice=None)
            return None
        with self._lock:
            hid = self.state.get("hero_id")
            picked_augs = list(self.state.get("picked_augments") or ())
        hero_obj = (self.store.heroes or {}).get(str(hid)) if hid else None
        hero_roles = list((hero_obj or {}).get("roles") or ())
        advice = live_stats_advisor.recommend_stat_anvil(
            data, hero_roles=hero_roles, picked_augments=picked_augs,
        )
        self._set(live_stats=data, stat_advice=advice)
        return advice

    def _poll_live_client_once(self) -> None:
        """局内轻量轮询本机 127.0.0.1:2999 纯只读接口；未开启或不可达时静默回退。"""
        if not getattr(self.settings, "live_client_readonly", True):
            if self.state.get("live_stats") is not None or self.state.get("stat_advice") is not None:
                self._set(live_stats=None, stat_advice=None)
            return
        try:
            data = self._live_reader().poll()
        except Exception:
            log.debug("本机 2999 实时属性读取跳过", exc_info=True)
            return
        if data is not None:
            self.update_live_stats(data)

    def _on_game_end(self) -> None:
        # 赛后大厅保留上局队友，方便对局结束后一键拉黑/避坑与登记胜负
        prev_mates = list(self.state.get("match_teammates") or ())
        self._clear_selection()
        if prev_mates:
            self._set(last_match_teammates=self._notebook().enrich(prev_mates))
        if self._detector is not None:
            self._detector.clear_tracking()
        self._cs_memo = None  # 选人缓存按截图尺寸分开存；改过窗口大小的旧尺寸不留到下一局
        self._last_lcu_self_at = 0.0  # 对局结束后下次回到客户端刷新自己的最新战绩
        log.info("对局结束")
        from .diagnostics import resource_summary
        log.info("运行资源：%s", resource_summary())
        self._data_wake.set()

    # ---------- 海克斯识别 ----------

    def _strip_step(self, visible: bool, since_hit: float) -> float:
        """已校准时多久查一次标题条（秒）：没在选海克斯时按 idle_scan_ms（默认和快扫一样，云控可调大），
        三选一开着、关掉后几秒内按 scan_interval_ms 快扫。对局里画面一直在动，标题条几乎每次都要认字
        （10-24 日志一局约 2500 次、每次约 35 毫秒 CPU）。"""
        ms = self.settings.scan_interval_ms
        if not visible and since_hit > getattr(self.settings, "active_hold_s", Settings.active_hold_s):
            ms = max(ms, self.settings.idle_scan_ms, self.auto_idle_ms())
        return ms / 1000 * self.settings.speed_factor

    def auto_idle_ms(self) -> float:
        """空闲时标题条读一次的间隔下限（毫秒），按最近几次认字的 CPU 时间算；还没测到时为 0。"""
        cpu = getattr(self, "_read_cpu_ms", None)
        factor = getattr(self.settings, "auto_idle_factor", Settings.auto_idle_factor)
        return min(AUTO_IDLE_MAX_MS, cpu * factor) if cpu and factor > 0 else 0.0

    def _track_read_cpu(self, det) -> None:
        """标题条这次真的认了字（不是用缓存）：更新每次认字 CPU 时间的滑动平均。"""
        c = getattr(det, "cost", None) or {}
        n, cpu = c.get("strip", 0), c.get("strip_cpu", 0.0)
        last_n, last_cpu = getattr(self, "_read_cpu_seen", (0, 0.0))
        self._read_cpu_seen = (n, cpu)
        if n <= last_n:  # 用了缓存，或这局计数刚清零
            return
        ms = (cpu - last_cpu) * 1000 / (n - last_n)
        old = getattr(self, "_read_cpu_ms", None)
        self._read_cpu_ms = ms if old is None else old * 0.8 + ms * 0.2

    def _fallback_every(self, confirmed: bool, proven: bool = False) -> float:
        """已校准时整块兜底扫描的间隔（秒）：还在用默认位置照常按 bootstrap 间隔扫；
        本机校准过按 fallback_scan_s（默认 30）；这局标题条已认出过三选一按 fallback_proven_s（默认 3600）。
        1.1.7：这局还没认出过时按 fallback_first_s（默认 5），四选一地图要靠整块扫描换成四张的布局。"""
        if not confirmed:
            return self.settings.bootstrap_interval_s * self.settings.speed_factor
        if proven:
            return float(max(self.settings.fallback_scan_s, self.settings.fallback_proven_s))
        first = getattr(self.settings, "fallback_first_s", Settings.fallback_first_s)
        return float(min(self.settings.fallback_scan_s, first))

    def _sync_vision_thread(self) -> None:
        """识别线程的优先级、效率模式按设置来（云控可改，启动后才取到云控也跟着变）；变了才重设、记日志。"""
        s = self.settings
        want = (getattr(s, "vision_priority", Settings.vision_priority), getattr(s, "vision_eco", Settings.vision_eco) is True,
                getattr(s, "vision_no_throttle", Settings.vision_no_throttle) is True)
        if want == getattr(self, "_vision_thread_mode", None):
            return
        eco = win.set_vision_thread(*want)
        actual = win.vision_thread_priority()
        if actual is not None and actual != want[0]:
            # 没设上（1.1.9）：下一轮再试，同一个要求只记一次；对照试验看到这行就不算进这一组
            if getattr(self, "_vision_thread_failed", None) != want:
                self._vision_thread_failed = want
                log.info("识别线程：优先级要%s，没设上（实际%s），稍后重试", PRIORITY_CN.get(want[0], want[0]),
                         PRIORITY_CN.get(actual, actual))
            return
        self._vision_thread_mode = want
        log.info("识别线程：优先级%s，效率模式%s", PRIORITY_CN.get(want[0], want[0]),
                 "已打开" if eco else "未打开（系统不支持）" if want[1] else "关（不让系统降频）" if want[2] else "关")

    def _garbled_due(self, proven: bool, done: int, since: float, waiting: bool) -> bool:
        """标题条读到半截名字：要不要马上整块扫描重新定位。不扫的原因记下来，局末写日志。"""
        s = self.settings
        if since < getattr(s, "garbled_rescan_s", Settings.garbled_rescan_s):
            return False  # 刚因为半截名字扫过
        why = ("已认出" if proven else "到上限" if done >= getattr(s, "garbled_rescan_max", Settings.garbled_rescan_max)
               else "整块间隔" if waiting else None)
        if why:
            skipped = self._garbled_skipped = getattr(self, "_garbled_skipped", {})
            skipped[why] = skipped.get(why, 0) + 1
        return why is None

    def _full_gap_end(self, started: float) -> float:
        """兜底、半截名字的整块扫描之后，下一次最早什么时候：按这次耗时 × full_scan_gap_x 拉开。"""
        end = time.monotonic()
        return end + (end - started) * getattr(self.settings, "full_scan_gap_x", Settings.full_scan_gap_x)

    def _log_full_scans(self) -> None:
        """局末：这局整块扫描按原因的次数和耗时、半截名字没重扫的原因，和当时的识别节奏设置（核对云控用）。"""
        stats = getattr(self, "_full_stats", None) or {}
        skipped = getattr(self, "_garbled_skipped", None) or {}
        if not stats and not skipped:
            return
        s = self.settings
        log.info("这局整块扫描：%s；半截名字没重扫：%s；设置：半截名字重扫间隔 %g 秒、每局最多 %d 次，整块间隔≥耗时×%g，"
                 "未认出时兜底 %g 秒，空闲间隔=认字CPU×%g，优先级%s，效率模式%s",
                 "，".join(f"{r} {n} 次共 {t:.1f} 秒" for r, (n, t) in stats.items()) or "无",
                 "，".join(f"{k} {n} 次" for k, n in skipped.items()) or "无",
                 getattr(s, "garbled_rescan_s", Settings.garbled_rescan_s),
                 getattr(s, "garbled_rescan_max", Settings.garbled_rescan_max),
                 getattr(s, "full_scan_gap_x", Settings.full_scan_gap_x),
                 self._fallback_every(True), getattr(s, "auto_idle_factor", Settings.auto_idle_factor),
                 PRIORITY_CN.get(getattr(s, "vision_priority", ""), "?"),
                 "开" if getattr(s, "vision_eco", False) is True
                 else "关（不让系统降频）" if getattr(s, "vision_no_throttle", False) is True else "关")
        self._full_stats, self._garbled_skipped = {}, {}

    def _vision_loop(self) -> None:
        from .vision import capture
        from .vision.detector import AugmentDetector

        self._sync_vision_thread()  # 认字和游戏抢 CPU 时让游戏先
        try:
            import cv2
            cv2.setNumThreads(1)  # OpenCV 缩图也默认开满核的线程池
        except Exception:
            pass
        last_full = last_strip = 0.0
        last_garbled = float("-inf")  # 上次因读到半截名字整块扫描的时间
        last_hit = float("-inf")  # 上次认出三选一的时间：之后 active_hold_s 秒内照常快扫
        visible = False
        misses = 0  # 刷新动画会短暂缺卡，连续 3 次识别不到才算关闭
        proven = None  # 这局标题条认出过三选一时的窗口尺寸：位置对了，兜底整块放慢
        verify_layout = False  # 这局标题条第一次认出后，整块核对一次是三张还是四张
        garbled_n = 0  # 这局因读到半截名字整块扫描了几次
        next_full = 0.0  # 兜底、半截名字整块扫描最早什么时候能再扫（按上次整块耗时拉开）
        while not self._stop.is_set():
            self._sync_vision_thread()
            if self.state["phase"] != "ingame":
                proven = None
                verify_layout = False
                garbled_n = 0
                if visible:
                    self._on_offer(None)
                    visible = False
                if self._detector is not None:
                    if (getattr(self._detector, "cost", None) or {}).get("strip") and getattr(self, "_read_cpu_ms", None):
                        log.info("这局空闲时标题条间隔：自动 %.0f 毫秒（每次认字 CPU 约 %.0f 毫秒）",
                                 max(self.settings.scan_interval_ms, self.settings.idle_scan_ms, self.auto_idle_ms())
                                 * self.settings.speed_factor, self._read_cpu_ms)
                    self._log_vision_cost(self._detector)
                self._log_full_scans()
                capture.release()  # 不在局内就关掉截屏实例：它占着上次截图大小的位图（4K 约 33MB），挂托盘时不该一直留着
                self.state["vision"]["status"] = "idle"
                self._rescan.wait(1.0)
                self._rescan.clear()
                continue
            hwnd = win.find_game_window()
            rect = win.client_rect(hwnd)
            if not rect or not win.is_foreground(hwnd):
                self.state["vision"]["status"] = "paused"
                self._stop.wait(0.5)
                continue
            if self._detector is None:
                self._detector = AugmentDetector(self._augment_matcher(), self.home / "calibration.json",
                    rarities={aid: a.get("rarity") for aid, a in self.store.augments.items()})
            det = self._detector
            det.color_check = getattr(self.settings, "color_check", "log")
            det.idle_ocr_guard = getattr(self.settings, "idle_ocr_guard", False) is True
            det.recheck_seconds = getattr(self.settings, "recheck_seconds", Settings.recheck_seconds)
            det.pending_seconds = getattr(self.settings, "pending_seconds", Settings.pending_seconds)
            det.low_match_reads = getattr(self.settings, "low_match_reads", Settings.low_match_reads)
            det.group_confirm = getattr(self.settings, "group_confirm", Settings.group_confirm)
            self._sync_augment_tables(det)
            det.ensure_calibration(rect.width, rect.height)
            if proven is not None and proven != (rect.width, rect.height):
                proven = None  # 换过窗口尺寸：换回来也要等标题条重新认出才放慢
            now = time.monotonic()
            forced = self._rescan.is_set()
            self._rescan.clear()
            offer, ran = None, False
            self._scan_discarded = False
            try:
                if det.calibrated_for(rect.width, rect.height) and not forced and verify_layout:
                    # 标题条按上一局的布局读到了卡：整块核对一次，四选一和三选一卡位错开半张，
                    # 用错布局只能读到半截名字。核对没找到卡不算这组关闭。
                    verify_layout = False
                    last_full = now
                    offer = self._observed_scan(det, rect, full=True, reason="layout", hwnd=hwnd)
                    ran = offer is not None
                elif det.calibrated_for(rect.width, rect.height) and not forced:
                    if now - last_strip >= self._strip_step(visible, now - last_hit):
                        last_strip = now
                        offer = self._observed_scan(det, rect, full=False, reason="titles", hwnd=hwnd)
                        ran = True
                        self._track_read_cpu(det)
                        hold = False
                        if offer is not None and not self._scan_discarded:
                            # 用错布局只能读到半截名字，不可能每张都认对；认全了就不用核对
                            check = (proven is None and offer.matched() < len(offer.slots)
                                     and cloud.feature("four_choice"))
                            # 1.2.0：这局第一次认出就没认全，张数还没确认，先不出推荐，等下一轮整块核对；
                            # 云控 features.count_switch=false 退回 1.1.9（先按标题条出推荐）
                            hold = check and not visible and cloud.feature("count_switch")
                            verify_layout = verify_layout or check
                            proven = (rect.width, rect.height)
                        # 一直识别不到：整块扫描一次，防止卡片位置变了
                        every = self._fallback_every(det.confirmed_for(rect.width, rect.height),
                                                     proven is not None)
                        suspect = getattr(det, "layout_suspect", False)
                        if suspect:
                            det.clear_layout_suspect()
                        idle = offer is None and not self._scan_discarded and not visible
                        try_other = getattr(det, "try_other_count", None)
                        if idle and suspect and proven is None and try_other and try_other(rect.width, rect.height):
                            # 1.2.0：先按另一种张数的位置读一次标题条（很快），不等整块扫描；
                            # 又读到半截名字时 try_other_count 换回原来的位置、返回 False，走下面的整块扫描
                            pass
                        elif idle and suspect and self._garbled_due(proven is not None, garbled_n, now - last_garbled,
                                                                    now < next_full):
                            # 标题条只读到半截名字：卡片数和定位不符（上一局三选一、这局四选一，或反过来），
                            # 马上整块扫描重新定位，不等兜底间隔（这局还没认出过时最长要等 fallback_first_s）
                            last_full = last_garbled = now
                            garbled_n += 1
                            started = time.monotonic()
                            offer = self._observed_scan(det, rect, full=True, reason="garbled", hwnd=hwnd)
                            next_full = self._full_gap_end(started)
                        elif idle and now - last_full > every and now >= next_full:
                            last_full = now
                            started = time.monotonic()
                            offer = self._observed_scan(det, rect, full=True, reason="fallback", hwnd=hwnd)
                            next_full = self._full_gap_end(started)
                        elif idle and proven is None and hasattr(det, "alternate_count"):
                            # 1.2.0：这局还没认出，本机三张、四张都认出过：下次换另一种张数的位置读标题条
                            det.alternate_count(rect.width, rect.height)
                        if hold:
                            offer = None  # 下一轮整块核对后再出推荐
                elif forced or now - last_full >= self.settings.bootstrap_interval_s * self.settings.speed_factor:
                    last_full = now
                    offer = self._observed_scan(det, rect, full=True,
                        reason="manual" if forced else "bootstrap", check_blank=True, hwnd=hwnd)
                    ran = True
            except Exception:
                log.exception("识别异常")
            self.state["vision"].update(status="scanning", calibrated=det.confirmed_for(rect.width, rect.height))
            if ran and getattr(self, "_scan_discarded", False):
                # 不把“旧画面被丢弃”累计成三次读空，也不再用旧客户区触发整块兜底。
                visible, misses, proven, verify_layout = False, 0, None, False
                last_full = last_strip = 0.0
                self._stop.wait(0.1)
                continue
            if ran:
                self.state["vision"]["last_scan"] = time.time()
                try:  # 评估出错（数据有怪值等）只记日志，识别线程照常跑，不能整局停掉
                    if offer is not None:
                        misses = 0
                        last_hit = now
                        self._unfreeze_offer_cursor()
                        if not visible:
                            self._save_offer_shot(rect)  # 趁浮窗还没画上去
                        visible = True
                        self._on_offer(offer)
                    elif visible:
                        misses += 1
                        if misses == 1:
                            # 首次读空（点击选卡后 <50ms）：立刻冻结关闭前最后一刻鼠标所在的卡片列，
                            # 杜绝等 3 帧（~1.1s）关窗时鼠标早已移向商店导致误记右侧卡片（如 精怪魔法→歌利亚巨人）
                            self._freeze_offer_cursor()
                        if misses >= 3:
                            visible = False
                            self._on_offer(None)
                except Exception:
                    log.exception("三选一评估异常")
            if visible and misses == 0:
                cur_offer = self.state.get("offer")
                if isinstance(cur_offer, dict):
                    self._sample_offer_cursor(cur_offer.get("boxes"))
            if not visible and not getattr(self, "_scan_discarded", False):
                self._aux_ingame_tick(rect)
            self._stop.wait(0.05 if (visible and misses == 0) else 0.1)

    def _scan_invalid_reason(self, context) -> str | None:
        """Win32 几何读取很轻；不用新截图/OCR 判断一张在途画面是否仍属于当前窗口。"""
        epoch, hwnd, rect = context
        if self.state.get("phase") != "ingame" or epoch != getattr(self, "_scan_epoch", 0):
            return "session"
        if win.find_game_window() != hwnd:
            return "window"
        current = win.client_rect(hwnd)
        # 同一窗口仅切后台/最小化时保留有效校准；浮层已有独立的前后台隐藏逻辑。
        if current is None and not win.is_foreground(hwnd):
            return None
        return "geometry" if current != rect else None

    def _discard_scan(self, det, context, reason: str) -> None:
        self._scan_discarded = True
        # 在途全扫描可能已写入定位；只失效内存，不删磁盘上的。磁盘上那份只在画面仍有效时才写，
        # 是本机确认过的位置：换回它，和刚启动时一样。以前置空后下一局先用默认位置，默认位置对不上的
        # 电脑（改过游戏界面缩放等）会整局每 3 秒整块扫描一次，直到再认出一组三选一。云控 calib_restore 可关
        det.clear_tracking()
        det.calibration = None
        restore = getattr(det, "restore_calibration", None)
        restored = bool(restore and getattr(getattr(self, "settings", None), "calib_restore", True) and restore())
        with self._lock:
            current = self.state.get("offer")
            if context[0] == getattr(self, "_scan_epoch", 0) or (current or {}).get("_scan_context") == context:
                self.state.update(offer=None, evaluation=None)
        now = time.monotonic()
        if now - getattr(self, "_scan_discard_logged_at", float("-inf")) >= 60:
            self._scan_discard_logged_at = now
            log.info("丢弃过时识别画面：reason=%s，%s", reason, "换回本机保存的位置" if restored else "下一轮重新定位")

    def _observed_scan(self, det, rect, *, full: bool, reason: str, check_blank: bool = False, hwnd: int = 0):
        """记录现有扫描耗时，并拒绝期间已换会话/窗口/客户区的结果。"""
        from dataclasses import replace
        from .vision import capture
        self._scan_sequence = getattr(self, "_scan_sequence", 0) + 1
        sequence = self._scan_sequence
        started = time.perf_counter()
        captured = None
        finished = None
        offer = None
        outcome = "error"
        self._scan_discarded = False
        context = (getattr(self, "_scan_epoch", 0), hwnd, rect) if hwnd else None
        try:
            if context and (invalid := self._scan_invalid_reason(context)):
                self._discard_scan(det, context, invalid)
                outcome = "stale"
                return None
            frame = capture.grab(rect if full else det.strip_rect(rect))
            captured = time.perf_counter()
            blank = check_blank and capture.is_blank(frame)
            if check_blank:
                self.state["vision"]["blank"] = blank
            if blank:
                outcome = "blank"
            else:
                defer = getattr(det, "defer_calibration_writes", None)
                with defer() if defer and context else nullcontext(None) as commit:
                    offer = det.scan_full(frame, (rect.left, rect.top)) if full else det.check_strip(frame, rect)
                    if context and (invalid := self._scan_invalid_reason(context)):
                        self._discard_scan(det, context, invalid)
                        outcome = "stale"
                        return None
                    if commit is not None:
                        commit()
                outcome = "matched" if offer is not None else "unmatched"
            finished = time.perf_counter()
            if blank and context and (invalid := self._scan_invalid_reason(context)):
                self._discard_scan(det, context, invalid)
                outcome = "stale"
                return None
            if offer is not None:
                offer = replace(offer, trace={"scan": sequence, "path": "full" if full else "strip",
                    "reason": reason, "started": started, "captured": captured, "finished": finished,
                    "capture_ms": (captured-started)*1000, "work_ms": (finished-captured)*1000,
                    "context": context})
            elif not blank:
                # 低命中批次仍可能已经读到一列新名字；关闭宽限不能继续画该列旧分数。
                pending = getattr(det, "pending_columns", (False, False, False))
                if any(pending):
                    self._mask_offer_columns(pending, context)
            return offer
        finally:
            if finished is None:
                finished = time.perf_counter()
            capture_ms = ((captured if captured is not None else finished)-started)*1000
            work_ms = (finished-captured)*1000 if captured is not None else 0.0
            path = "full" if full else "strip"
            if full:  # 局末按原因汇总（下面的扫描诊断一分钟最多记一条，数不全）
                stats = self._full_stats = getattr(self, "_full_stats", None) or {}
                n, secs = stats.get(reason, (0, 0.0))
                stats[reason] = (n + 1, secs + finished - started)
            logged = getattr(self, "_slow_scan_logged", {})
            if finished-started >= 1 and finished-logged.get(path, float("-inf")) >= 60:
                logged[path] = finished
                self._slow_scan_logged = logged
                log.info("扫描诊断：scan=%d path=%s reason=%s window=%dx%d confirmed=%s capture=%.0fms work=%.0fms total=%.0fms outcome=%s stage=%s matches=%d",
                         sequence, path, reason, rect.width, rect.height, det.confirmed_for(rect.width, rect.height),
                         capture_ms, work_ms, (finished-started)*1000,
                         outcome, "work" if captured is not None else "capture", offer.matched() if offer is not None else 0)

    @staticmethod
    def _log_vision_cost(det) -> None:
        c = det.cost
        if c["strip"] or c["full"]:
            def avg(k, n):
                return c[k] * 1000 / max(1, c[n])
            log.info("这局认字：标题条 %d 次（平均 %.0f 毫秒，CPU %.0f），整块扫描 %d 次（平均 %.0f 毫秒，CPU %.0f），标题OCR %d 次",
                     c["strip"], avg("strip_s", "strip"), avg("strip_cpu", "strip"),
                     c["full"], avg("full_s", "full"), avg("full_cpu", "full"), c.get("strip_ocr", 0))
            log.info("这局识别诊断：全域文本行=%d 全域名字匹配=%d 条带缓存=%d 标题名字拒绝=%d 颜色冲突拒绝=%d 颜色冲突按名字认=%d 待确认观察=%d",
                     c.get("full_lines", 0), c.get("full_matches", 0), c.get("strip_cache", 0),
                     c.get("name_reject", 0), c.get("color_reject", 0), c.get("color_trust", 0), c.get("pending", 0))
            log.info("这局标题优先：检测框=%d 实际认字=%d 提前完成=%d 重复名字拒绝=%d 同名多处=%d",
                     c.get("full_detected", 0), c.get("full_recognized", 0), c.get("full_early", 0),
                     c.get("full_duplicate_reject", 0), c.get("full_repeat_name", 0))
            log.info("这局空闲检查：像素检查=%d 跳过读字=%d 检查异常=%d",
                     c.get("idle_probe", 0), c.get("idle_skipped", 0), c.get("idle_probe_errors", 0))
        det.cost = dict.fromkeys(c, 0)

    SHOTS_KEEP = 3

    def _save_offer_shot(self, rect) -> None:
        """前几次出现三选一时存一张全屏截图（缩到 1920 宽），用来核对浮窗位置；存够就不再截。"""
        folder = self.home / "shots"
        try:
            if folder.is_dir() and len(list(folder.glob("offer_*.jpg"))) >= self.SHOTS_KEEP:
                return
            from .vision import capture
            frame = capture.grab(rect, mask=False)  # 核对浮窗位置用：要原样
        except Exception:
            log.exception("截图失败")
            return

        def save():
            try:
                import cv2
                from .vision.detector import _resize
                img = _resize(frame, min(1.0, 1920 / max(1, frame.shape[1])))
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
                if ok:
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / time.strftime("offer_%Y%m%d_%H%M%S.jpg")).write_bytes(buf.tobytes())
            except Exception:
                log.exception("截图保存失败")
        threading.Thread(target=save, daemon=True).start()

    def _mask_offer_columns(self, pending, context=None) -> None:
        with self._lock:
            current = self.state.get("offer")
            if (not current or self.state.get("phase") != "ingame"
                    or (context and context[0] != getattr(self, "_scan_epoch", 0))):
                return
            before = tuple(current.get("pending_columns") or (False,) * len(current["slots"]))
            if len(pending) != len(before):
                return  # 三选一和四选一之间切换：列号对不上，不按列遮
            masked = tuple(a or b for a, b in zip(before, pending))
            if tuple(before) != masked:
                self._evaluation_revision += 1  # 在途重算不能把旧可见状态带回来。
                current["pending_columns"] = masked

    @staticmethod
    def _infer_offer_cursor_col(boxes, cursor_xy: tuple[int, int] | None) -> int | None:
        """根据物理鼠标坐标与三选一标题框区域，推断玩家当前指向/点击了哪一张海克斯卡片（0/1/2/3）。"""
        if not boxes or not cursor_xy or len(cursor_xy) != 2:
            return None
        cx, cy = int(cursor_xy[0]), int(cursor_xy[1])
        if cx <= 0 and cy <= 0:
            return None
        valid = [
            (idx, b)
            for idx, b in enumerate(boxes)
            if isinstance(b, (list, tuple)) and len(b) == 4 and b[2] > b[0] and b[3] > b[1]
        ]
        if not valid:
            return None
        valid.sort(key=lambda item: (item[1][0] + item[1][2]) / 2.0)
        avg_w = sum(b[2] - b[0] for _, b in valid) / len(valid)
        avg_h = sum(b[3] - b[1] for _, b in valid) / len(valid)
        y_top = min(b[1] for _, b in valid) - avg_h * 3.8
        # 下沿严格收紧到卡片正文底边，排除卡片正下方的「重随 C 按钮」，避免点重随误记该列
        y_bot = max(b[3] for _, b in valid) + avg_h * 4.8
        if not (y_top <= cy <= y_bot):
            return None
        centers = [(idx, (b[0] + b[2]) / 2.0, b[0], b[2]) for idx, b in valid]
        pad_x = max(24.0, avg_w * 0.45)
        if cx < centers[0][2] - pad_x or cx > centers[-1][3] + pad_x:
            return None
        for pos, (idx, center_x, _x0, _x1) in enumerate(centers):
            left_bound = float("-inf") if pos == 0 else (centers[pos - 1][1] + center_x) / 2.0
            right_bound = float("inf") if pos == len(centers) - 1 else (center_x + centers[pos + 1][1]) / 2.0
            if left_bound <= cx <= right_bound:
                return idx
        return None

    def _sample_offer_cursor(self, boxes) -> int | None:
        if getattr(self, "_offer_cursor_frozen", False):
            return getattr(self, "_frozen_offer_cursor_col", None)
        try:
            pos = win.cursor_pos()
        except Exception:
            return None
        col = self._infer_offer_cursor_col(boxes, pos)
        if col is not None:
            self._last_offer_cursor_col = col
            self._last_offer_cursor_at = time.monotonic()
        return col

    def _freeze_offer_cursor(self) -> None:
        if getattr(self, "_offer_cursor_frozen", False):
            return
        self._offer_cursor_frozen = True
        self._frozen_offer_cursor_col = getattr(self, "_last_offer_cursor_col", None)
        self._frozen_offer_cursor_at = float(getattr(self, "_last_offer_cursor_at", 0.0) or 0.0)

    def _unfreeze_offer_cursor(self) -> None:
        self._offer_cursor_frozen = False
        self._frozen_offer_cursor_col = None
        self._frozen_offer_cursor_at = 0.0

    def _record_offer_pick(self, prev: dict | None) -> str | None:
        """三选一关闭时，优先按「卡片消失前冻结的鼠标列」记录玩家选中的海克斯，并归档本轮候选池供 Tab 双重巩固。"""
        if not isinstance(prev, dict):
            return None
        prev_slots = [str(s) if s else "" for s in (prev.get("slots") or ())]
        non_empty = [s for s in prev_slots if s]
        round_seen = list(getattr(self, "_current_offer_seen", ()) or ())
        round_candidates = list(dict.fromkeys(non_empty + [str(x) for x in round_seen if x]))
        self._current_offer_seen = []
        if non_empty:
            self.state["last_offer_slots"] = list(dict.fromkeys(non_empty))

        now = time.monotonic()
        col: int | None = None
        # 1. 最高优先：卡片首次消失瞬间冻结的鼠标列（避免等 3 帧 1.1s 后鼠标漂移到右侧商店/别的卡位）
        if getattr(self, "_offer_cursor_frozen", False):
            f_col = getattr(self, "_frozen_offer_cursor_col", None)
            f_at = float(getattr(self, "_frozen_offer_cursor_at", 0.0) or 0.0)
            if f_col is not None and (now - f_at) <= 4.0:
                col = f_col
        # 2. 次优先：卡片可见期间最后一次落入卡片正文区域的鼠标列
        if col is None:
            last_col = getattr(self, "_last_offer_cursor_col", None)
            last_at = float(getattr(self, "_last_offer_cursor_at", 0.0) or 0.0)
            if last_col is not None and (now - last_at) <= 3.5:
                col = last_col
        # 3. 仅当前两项都为空（如无历史采样或单测直接触发关闭）才读当前鼠标位置
        if col is None:
            self._unfreeze_offer_cursor()
            col = self._sample_offer_cursor(prev.get("boxes"))

        self._unfreeze_offer_cursor()
        self._last_offer_cursor_col = None
        self._last_offer_cursor_at = 0.0

        picked_aid: str | None = None
        if col is not None and 0 <= col < len(prev_slots) and prev_slots[col]:
            picked_aid = prev_slots[col]
            cur = [str(x) for x in (self.state.get("picked_augments") or ()) if x]
            if picked_aid not in cur:
                cur.append(picked_aid)
                self.state["picked_augments"] = cur
                aug_name = ((getattr(self.store, "augments", None) or {}).get(picked_aid) or {}).get("name") or picked_aid
                log.info("已自动记录玩家选中的海克斯：%s（%s，列 %d）", picked_aid, aug_name, col)
            else:
                picked_aid = None

        if round_candidates:
            hist = list(self.state.get("offer_history") or ())
            hist.append({
                "candidates": round_candidates,
                "final_slots": non_empty,
                "picked": picked_aid or (prev_slots[col] if col is not None and 0 <= col < len(prev_slots) else None),
                "confirmed": False,
            })
            self.state["offer_history"] = hist[-8:]
        return picked_aid

    def _on_offer(self, offer) -> None:
        context = (offer.trace or {}).get("context") if offer is not None else None
        if context and (invalid := self._scan_invalid_reason(context)):
            self._discard_scan(self._detector, context, invalid)
            return
        picked_new: str | None = None
        with self._lock:
            prev = self.state.get("offer")
            if offer is None:
                self._evaluation_revision += 1
                if self.state.get("phase") == "ingame" and prev is not None:
                    picked_new = self._record_offer_pick(prev)
                self.state.update(offer=None, evaluation=None)
            elif self.state["phase"] != "ingame" or (context and context[0] != getattr(self, "_scan_epoch", 0)):
                return  # 这帧识别完成时已经退出对局，不再发布旧卡片。
            elif getattr(offer, "group_changed", False):
                self._evaluation_revision += 1
                if prev is not None:
                    picked_new = self._record_offer_pick(prev)
                self.state.update(offer=None, evaluation=None)
            else:
                self._sample_offer_cursor(offer.boxes)
                slots = list(offer.slots)
                seen_buf = list(getattr(self, "_current_offer_seen", ()) or ())
                for s_id in slots:
                    if s_id and str(s_id) not in seen_buf:
                        seen_buf.append(str(s_id))
                self._current_offer_seen = seen_buf
                if prev and prev.get("corrected") and len(prev["slots"]) == len(slots):
                    slots = [s or p for s, p in zip(slots, prev["slots"])]
                if prev and prev["slots"] == slots:
                    if tuple(prev.get("pending_columns", ())) != tuple(offer.pending_columns):
                        self._evaluation_revision += 1
                    # 卡片内容不变也可能移动或切换分辨率：保留评分，更新绘制坐标。
                    prev.update(texts=offer.texts, scores=offer.scores, boxes=offer.boxes, at=offer.at,
                                padded=offer.padded, source=offer.source, observation=offer.observation,
                                pending_columns=offer.pending_columns, _scan_context=context)
                    return
                if prev and len(prev["slots"]) == len(slots):
                    # 新分数尚未算好也先隐藏已换卡列，另外两列继续画原来的完整结果。
                    self._mask_offer_columns([p or old != new for p, old, new in
                                              zip(offer.pending_columns, prev["slots"], slots)], context)
                # 追踪每列是否已使用过单次重随：同组内有已知卡位换成了不同海克斯，且非整组同时换卡
                if prev and len(prev["slots"]) == len(slots):
                    prev_rerolled = list(prev.get("rerolled_columns") or (False,) * len(slots))
                    changed_known = [
                        i for i, (old, new) in enumerate(zip(prev["slots"], slots))
                        if old is not None and new is not None and old != new
                    ]
                    if len(slots) >= 2 and len(changed_known) >= len(slots):
                        rerolled_columns = (False,) * len(slots)
                    else:
                        if not prev.get("corrected"):
                            for i in changed_known:
                                prev_rerolled[i] = True
                        rerolled_columns = tuple(prev_rerolled)
                else:
                    rerolled_columns = (False,) * len(slots)
                # 每列从什么时候开始没认出（浮窗前几秒写「识别中」，卡刚翻出来字没读全时不闪「未知」）
                now = time.monotonic()
                before = (prev or {}).get("unread_since") or [None] * len(slots)
                unread_since = [None if s else (before[i] if i < len(before) and before[i] is not None
                                                and prev and not prev["slots"][i] else now)
                                for i, s in enumerate(slots)]
                next_offer = {"slots": slots, "texts": offer.texts, "scores": offer.scores,
                              "boxes": offer.boxes, "at": offer.at, "padded": offer.padded,
                              "source": offer.source, "observation": offer.observation,
                              "unread_since": unread_since, "pending_columns": offer.pending_columns,
                              "rerolled_columns": rerolled_columns,
                              "_scan_context": context}
        if offer is None or getattr(offer, "group_changed", False):
            # 选完海克斯后若已有实时面板属性，立刻重算暴击溢出豁免与属性建议（如 1336 升级：无尽之刃）
            if picked_new and isinstance(self.state.get("live_stats"), dict):
                self.update_live_stats(self.state.get("live_stats"))
            return
        # 计算期间保留上一对完整结果；新卡片和新评分一起发布，避免定时刷新的界面读到空评分而整组隐藏。
        evaluation = self._reevaluate(next_offer)
        trace = offer.trace
        if evaluation is not None and trace is not None:
            published = time.perf_counter()
            log.info("推荐状态发布：scan=%d path=%s reason=%s source=%s observation=%d capture=%.0fms work=%.0fms after=%.0fms total=%.0fms frame_age=%.0fms",
                     trace["scan"], trace["path"], trace["reason"], offer.source, offer.observation,
                     trace["capture_ms"], trace["work_ms"], (published-trace["finished"])*1000,
                     (published-trace["started"])*1000, (published-trace["captured"])*1000)

    def _reevaluate(self, next_offer: dict | None = None) -> dict | None:
        with self._lock:
            self._evaluation_revision += 1
            revision = self._evaluation_revision
            previous = self.state.get("offer")
            offer = next_offer if next_offer is not None else previous
            hid = self.state.get("hero_id")
            slots = list(offer["slots"]) if offer else None
        if not offer:
            return None
        with getattr(self.store, "_lock", nullcontext()):
            ev = recommend.evaluate(self.store, hid, slots, self.settings.smoothing_games)
            recommend.apply_reroll_state(ev, offer.get("rerolled_columns"))
            # 若已获取本机 2999 实时属性，为会导致暴击溢出的暴击类海克斯卡附加预警标记
            live_stats = self.state.get("live_stats")
            picked_augs = list(self.state.get("picked_augments") or ())
            aug_crit_warn = live_stats_advisor.crit_overflow_warning(
                live_stats, picked_augments=picked_augs, added_crit=0.25,
            )
            if aug_crit_warn and isinstance(ev, dict):
                augs_dict = getattr(self.store, "augments", None) or {}
                for slot_r in (ev.get("slots") or ()):
                    aid = slot_r.get("augment_id")
                    meta = augs_dict.get(str(aid)) if aid else None
                    if live_stats_advisor.is_crit_augment(aid, meta):
                        slot_r["crit_warning"] = aug_crit_warn["short_badge"]
                        slot_r["crit_warning_detail"] = aug_crit_warn["detail"]
        context = offer.get("_scan_context")
        if context and (invalid := self._scan_invalid_reason(context)):
            self._discard_scan(self._detector, context, invalid)
            return None
        with self._lock:
            # 后台重算期间可能已结束对局、换英雄或刷新卡片，不能覆盖新状态。
            if (revision != self._evaluation_revision
                    or self.state.get("offer") is not previous or self.state.get("hero_id") != hid
                    or (next_offer is not None and self.state["phase"] != "ingame")
                    or (context and context[0] != getattr(self, "_scan_epoch", 0))
                    or offer["slots"] != slots):
                return None
            self.state.update(offer=offer, evaluation=ev)
        key = (hid, tuple(slots))
        if key != self._last_eval_log:
            self._last_eval_log = key
            log.info("三选一（%s）：%s｜%s", (self.store.heroes.get(str(hid)) or {}).get("name") or "未识别英雄",
                     "；".join(f"{s.get('name') or _unread(offer, i)} {s['verdict']}"
                              + (f" {s['score']:+.1f}" if s.get("score") is not None else "")
                              + (f"（{s['basis']}）" if s.get("basis") else "") for i, s in enumerate(ev["slots"])),
                     ev["advice"])
        return ev
