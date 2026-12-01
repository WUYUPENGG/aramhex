"""第 1 阶段 · 统一识别状态协议与公共防抖工具。

供商店（shop）、底部装备栏（inventory）、加载页（loading）和记分板（scoreboard）共用：
- 统一识别状态分层：confirmed / candidate / uncertain
- 统一来源优先级：manual > loading_ocr > scoreboard_ocr / hud_inventory / shop_ocr
- 公共 N 帧防抖与低质量帧滞回（SlotHysteresis / FrameDebouncer）
- 背包状态与敌方阵容合并状态机（低质量帧或部分识别绝不破坏已确认状态）
"""

from __future__ import annotations

import time
from typing import Any


SOURCE_PRIORITY: dict[str, int] = {
    "manual": 100,
    "loading_ocr": 70,
    "shop_inventory": 50,
    "scoreboard_ocr": 40,
    "hud_inventory": 40,
    "shop_ocr": 40,
    "unknown": 0,
}

# 女神泪系自动进化成装映射（关店期间在地图上自动满层进化时允许旧 ID 替换为新 ID）
_TEAR_EVOLUTION_PAIRS: dict[str, str] = {
    "3004": "3042",  # 魔宗 → 魔切
    "3003": "3040",  # 大天使之杖 → 炽天使之拥
    "3119": "3121",  # 凛冬之临 → 末日寒冬
}


def source_priority(source: str | None) -> int:
    return SOURCE_PRIORITY.get(str(source or ""), 0)


class FrameDebouncer:
    """通用 N 帧一致性防抖器：低质量帧只记候选，连续 N 帧一致才晋升为确认值。"""

    def __init__(self, initial: Any = None, *, confirm_frames: int = 2):
        self.confirm_frames = max(1, int(confirm_frames))
        self.confirmed: Any = initial
        self.candidate: Any = None
        self.streak: int = 0
        self.degraded_streak: int = 0
        self.stable: bool = True

    def reset(self, initial: Any = None) -> None:
        self.confirmed = initial
        self.candidate = None
        self.streak = 0
        self.degraded_streak = 0
        self.stable = True

    def observe(
        self,
        value: Any,
        *,
        low_quality: bool = False,
        instant: bool = False,
        required_frames: int | None = None,
    ) -> tuple[Any, bool]:
        """记录一帧观测值，返回 (当前确认值, 本帧是否发生了确认值变更)。"""
        if low_quality:
            self.degraded_streak += 1
            self.candidate = value if value != self.confirmed else None
            self.streak = 0
            self.stable = value == self.confirmed
            return self.confirmed, False

        self.degraded_streak = 0
        if value == self.confirmed:
            self.candidate = None
            self.streak = 0
            self.stable = True
            return self.confirmed, False

        need = 1 if instant else max(1, int(required_frames or self.confirm_frames))
        if value == self.candidate:
            self.streak += 1
        else:
            self.candidate = value
            self.streak = 1

        if self.streak >= need:
            self.confirmed = value
            self.candidate = None
            self.streak = 0
            self.stable = True
            return self.confirmed, True

        self.stable = False
        return self.confirmed, False

    @property
    def status(self) -> str:
        if self.stable and self.confirmed:
            return "confirmed"
        if self.candidate is not None:
            return "candidate"
        return "confirmed" if self.confirmed else "uncertain"


class SlotHysteresis:
    """商店格子跨帧滞回与低质量帧容错窗口。"""

    def __init__(self, hold_misses: int = 2):
        self.hold_misses = max(0, int(hold_misses))
        self.ctx: tuple | None = None
        self._slots: dict[tuple[int, int], tuple[dict, int]] = {}
        self.degraded_streak: int = 0

    def clear(self) -> None:
        self.ctx = None
        self._slots.clear()
        self.degraded_streak = 0

    @property
    def has_slots(self) -> bool:
        return bool(self._slots)

    def update(self, ctx: tuple, slots: list[dict], *, degraded: bool = False) -> list[dict]:
        """同一上下文下按空间桶保持格子稳定；低质量帧沿用上一帧上下文不误判切换页签。"""
        if degraded:
            self.degraded_streak += 1
            # 低质量帧下若分辨率与窗口原点一致，沿用上一帧上下文避免误把遮挡帧当成切换页签
            if self.ctx is not None and self._slots and self.ctx[:3] == ctx[:3]:
                ctx = self.ctx
        else:
            self.degraded_streak = 0

        if ctx != self.ctx:
            self.ctx = ctx
            self._slots = {}

        current_keys: set[tuple[int, int]] = set()
        for s in slots:
            bx = s.get("box") or (0, 0, 0, 0)
            key = (int((bx[0] + bx[2]) // 24), int((bx[1] + bx[3]) // 24))
            current_keys.add(key)
            self._slots[key] = (dict(s), 0)

        expired: list[tuple[int, int]] = []
        for key, (saved, misses) in list(self._slots.items()):
            if key not in current_keys:
                if misses + 1 <= self.hold_misses:
                    self._slots[key] = (saved, misses + 1)
                else:
                    expired.append(key)
        for key in expired:
            self._slots.pop(key, None)

        out = [dict(saved) for saved, _ in self._slots.values()]
        out.sort(key=lambda s: ((s.get("box") or (0, 0, 0, 0))[1], (s.get("box") or (0, 0, 0, 0))[0]))
        return out


def empty_inventory_state() -> dict:
    """标准背包状态结构（与商店开关解耦，新局重置时归零）。"""
    return {
        "confirmed": [],
        "candidate": [],
        "missing_slots": [0, 1, 2, 3, 4, 5],
        "confidence": 0.0,
        "updated_at": 0.0,
        "source": "hud_inventory",
        "stable": True,
        "status": "uncertain",
    }


class InventoryTracker:
    """底部 6 格装备栏独立追踪器：商店关闭、低质量帧或主动装冷却/变暗遮挡绝不清空已确认已购进度。"""

    def __init__(self, confirm_frames: int = 2, empty_confirm_frames: int = 3):
        self._debouncer = FrameDebouncer(initial=[], confirm_frames=confirm_frames)
        self.empty_confirm_frames = max(2, int(empty_confirm_frames))
        self._missing_slots: list[int] = [0, 1, 2, 3, 4, 5]
        self._slot_confirmed: dict[int, str] = {}
        self._confidence: float = 0.0
        self._updated_at: float = 0.0
        self._source: str = "hud_inventory"

    def reset(self) -> None:
        self._debouncer.reset(initial=[])
        self._missing_slots = [0, 1, 2, 3, 4, 5]
        self._slot_confirmed = {}
        self._confidence = 0.0
        self._updated_at = 0.0
        self._source = "hud_inventory"

    def observe(
        self,
        items: list[str],
        *,
        scores: list[float] | None = None,
        missing_slots: list[int] | None = None,
        slot_items: dict[int, str] | None = None,
        occluded_slots: list[int] | None = None,
        source: str = "hud_inventory",
        low_quality: bool = False,
        shop_open: bool | None = None,
        locked_item_ids: set[str] | frozenset[str] | None = None,
        now: float | None = None,
    ) -> dict:
        effective_slots: dict[int, str] = {}
        if slot_items is not None:
            for k, v in slot_items.items():
                if v:
                    effective_slots[int(k)] = str(v)

        clean: list[str] = []
        seen: set[str] = set()
        for x in items or ():
            sx = str(x)
            if sx and sx not in seen:
                seen.add(sx)
                clean.append(sx)

        # 非空但本帧未识别的槽位（如主动装备冷却倒计时/死亡灰化/悬停提示遮挡）：沿用该槽位已确认装备，绝不误判为已卖掉
        if occluded_slots and self._slot_confirmed:
            for s_idx in occluded_slots:
                prev_iid = self._slot_confirmed.get(int(s_idx))
                if prev_iid and int(s_idx) not in effective_slots:
                    effective_slots[int(s_idx)] = prev_iid
                    if prev_iid not in seen:
                        seen.add(prev_iid)
                        clean.append(prev_iid)

        cur_confirmed: list[str] = list(self._debouncer.confirmed or ())
        # 关店期间大件成装只进不出：英雄阵亡灰屏/复活淡入/主动装冷却或 HUD 遮挡期间无法售出成装，
        # 仅在商店打开后（shop_open=True）才允许撤销或替换已确认的成装（女神泪满层自动进化除外）。
        if shop_open is False and locked_item_ids and cur_confirmed:
            prev_slot_by_iid = {iid: idx for idx, iid in self._slot_confirmed.items()}
            for prev_iid in cur_confirmed:
                if prev_iid in seen or prev_iid not in locked_item_ids:
                    continue
                evolved = _TEAR_EVOLUTION_PAIRS.get(prev_iid)
                if evolved and evolved in seen:
                    continue
                seen.add(prev_iid)
                clean.append(prev_iid)
                prev_slot = prev_slot_by_iid.get(prev_iid)
                if prev_slot is not None and prev_slot not in effective_slots:
                    effective_slots[prev_slot] = prev_iid

        # 首次干净识别或严格新增装备（购买新件）立即晋升；删减/替换需连续帧防抖；清空需更长确认窗
        is_pure_addition = bool(clean) and set(cur_confirmed).issubset(set(clean))
        req = self.empty_confirm_frames if (not clean and cur_confirmed) else self._debouncer.confirm_frames
        confirmed, changed = self._debouncer.observe(
            clean,
            low_quality=low_quality,
            instant=is_pure_addition,
            required_frames=req,
        )

        if not low_quality and (changed or clean == confirmed):
            if slot_items is not None:
                self._slot_confirmed = dict(effective_slots)
            if scores:
                self._confidence = round(sum(float(s) for s in scores) / len(scores), 3)
            elif clean:
                self._confidence = 1.0
            else:
                self._confidence = 0.0
            if missing_slots is not None:
                self._missing_slots = [int(i) for i in missing_slots]
            else:
                self._missing_slots = list(range(len(clean), 6))
            self._source = source or "hud_inventory"
            self._updated_at = float(time.time() if now is None else now)

        return self.snapshot()

    def snapshot(self) -> dict:
        confirmed = list(self._debouncer.confirmed or ())
        candidate = list(self._debouncer.candidate) if isinstance(self._debouncer.candidate, list) else []
        if confirmed and self._debouncer.stable:
            status = "confirmed"
        elif candidate or (not self._debouncer.stable):
            status = "candidate"
        else:
            status = "uncertain"
        return {
            "confirmed": confirmed,
            "candidate": candidate,
            "missing_slots": list(self._missing_slots),
            "confidence": self._confidence,
            "updated_at": self._updated_at,
            "source": self._source,
            "stable": self._debouncer.stable,
            "status": status,
        }


class EnemyRosterState:
    """敌方 5 槽位来源优先级状态机：手动录入 > 加载页确认 > 记分板识别。

    - 低优先级来源绝不删除或覆盖高优先级来源的英雄；
    - 记分板首次写入需达到最低确认条件（敌方 ≥ min_scoreboard_instant 人，或连续 confirm_frames 帧一致）；
    - 保留每个槽位的来源与置信度，供规则引擎只消费确认集合。
    """

    def __init__(self, *, scoreboard_confirm_frames: int = 2, min_scoreboard_instant: int = 3):
        self.min_scoreboard_instant = max(1, int(min_scoreboard_instant))
        self._slots: list[dict | None] = [None] * 5
        self._sb_debouncer = FrameDebouncer(initial=None, confirm_frames=scoreboard_confirm_frames)

    def reset(self) -> None:
        self._slots = [None] * 5
        self._sb_debouncer.reset(initial=None)

    def _present_ids(self) -> set[str]:
        return {s["hero_id"] for s in self._slots if s is not None and s.get("hero_id")}

    def apply_manual(self, hero_ids: list[str] | None) -> list[dict]:
        """手动录入拥有最高优先级：显式替换全部槽位，传空则清空敌方阵容。"""
        self._slots = [None] * 5
        if not hero_ids:
            return []
        seen: set[str] = set()
        idx = 0
        for raw in hero_ids:
            if not raw or idx >= 5:
                continue
            hid = str(raw)
            if hid in seen:
                continue
            seen.add(hid)
            self._slots[idx] = {
                "slot": idx,
                "hero_id": hid,
                "source": "manual",
                "confidence": 1.0,
                "confirmed": True,
            }
            idx += 1
        return self.confirmed_entries()

    def merge_entries(
        self,
        entries: list[dict],
        *,
        source: str,
        require_scoreboard_confirm: bool = False,
    ) -> tuple[list[dict], bool]:
        """按来源优先级将识别条目合并进 5 个槽位，返回 (确认条目列表, 本次是否允许写入)。"""
        prio = source_priority(source)
        normalized: list[dict] = []
        for idx, item in enumerate(entries or ()):
            if not isinstance(item, dict):
                continue
            hid = item.get("hero_id")
            if not hid:
                continue
            slot = int(item.get("slot", idx))
            if not (0 <= slot < 5):
                continue
            conf = float(item.get("confidence", item.get("hero_score", 0.0)) or 0.0)
            normalized.append({
                "slot": slot,
                "hero_id": str(hid),
                "source": source,
                "confidence": round(conf, 3),
                "confirmed": True,
            })

        if require_scoreboard_confirm:
            sig = tuple((e["slot"], e["hero_id"]) for e in sorted(normalized, key=lambda x: x["slot"]))
            if not sig:
                return self.confirmed_entries(), False
            instant = len({e["hero_id"] for e in normalized}) >= self.min_scoreboard_instant
            confirmed_sig, _ = self._sb_debouncer.observe(sig, instant=instant)
            if confirmed_sig != sig:
                # 记分板尚未达到最低确认条件（既不足 3 人也不足 2 帧一致），不写入敌方集合
                return self.confirmed_entries(), False

        if not normalized:
            return self.confirmed_entries(), bool(self.confirmed_entries())

        # 按槽位合并：先处理物理槽位匹配，再对被高优先级占用的槽位找空位补全
        deferred: list[dict] = []
        for entry in normalized:
            hid = entry["hero_id"]
            slot = entry["slot"]
            existing_same_hero = next((s for s in self._slots if s is not None and s["hero_id"] == hid), None)
            if existing_same_hero is not None:
                # 同一英雄已在阵容中：同优先级下可刷新更高置信度，高优先级保持不变
                if source_priority(existing_same_hero["source"]) == prio and entry["confidence"] > existing_same_hero["confidence"]:
                    existing_same_hero["confidence"] = entry["confidence"]
                continue

            cur = self._slots[slot]
            if cur is None:
                self._slots[slot] = dict(entry)
            else:
                cur_prio = source_priority(cur["source"])
                if prio > cur_prio:
                    self._slots[slot] = dict(entry)
                elif prio == cur_prio:
                    if entry["confidence"] > float(cur.get("confidence") or 0.0):
                        self._slots[slot] = dict(entry)
                else:
                    # 目标槽位被更高优先级占用，稍后尝试补入剩余空槽位
                    deferred.append(entry)

        for entry in deferred:
            hid = entry["hero_id"]
            if hid in self._present_ids():
                continue
            free_slot = next((i for i, s in enumerate(self._slots) if s is None), None)
            if free_slot is None:
                break
            placed = dict(entry)
            placed["slot"] = free_slot
            self._slots[free_slot] = placed

        return self.confirmed_entries(), bool(self.confirmed_entries())

    def confirmed_entries(self) -> list[dict]:
        return [dict(s) for s in self._slots if s is not None and s.get("hero_id")]

    def primary_source(self) -> str | None:
        entries = self.confirmed_entries()
        if not entries:
            return None
        best = max(entries, key=lambda e: source_priority(e.get("source")))
        return str(best["source"])

    def sources(self) -> list[str]:
        seen: list[str] = []
        for e in sorted(self.confirmed_entries(), key=lambda x: -source_priority(x.get("source"))):
            src = str(e.get("source") or "")
            if src and src not in seen:
                seen.append(src)
        return seen
