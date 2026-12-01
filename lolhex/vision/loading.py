"""模块 C：对局加载界面敌方 5 名英雄识别（头像比对优先 + OCR 英雄名兜底）。

性能与状态设计：
- 优先使用 IconBank 矩阵向量比对 5 个敌方卡片头像（<2ms，不跑 OCR）；
- 遇到皮肤原画与默认头像差异过大时，才对该空槽位用单行 OCR 读英雄名兜底；
- 物理卡槽 0–4 固定不变，缺失槽位以 hero_id=None 占位，绝不因漏检导致后续槽位前移；
- 连续 confirm_frames 帧（默认 2 帧）按物理卡槽投票确认后冻结（confirm_frames=1 时单帧认齐 5 人立即冻结），整局不再重复扫描。
- 卡片比例坐标集中在 ENEMY_PORTRAITS / ENEMY_NAMES，拿到加载界面实机截图后可直接校准。
"""

from __future__ import annotations

import logging
from collections import Counter

from .portraits import IconBank
from .shop import resolve_box

log = logging.getLogger(__name__)

REF_W, REF_H = 1920, 1080


def _r(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    return (x0 / REF_W, y0 / REF_H, x1 / REF_W, y1 / REF_H)


# 加载界面下半排 5 张敌方英雄卡片比例坐标（1920×1080 基准，待实机截图校准）
_CARD_XS = (180, 500, 820, 1140, 1460)
ENEMY_PORTRAITS: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(x + 40, 595, x + 240, 795) for x in _CARD_XS
)
ENEMY_NAMES: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(x + 20, 860, x + 260, 905) for x in _CARD_XS
)


def _crop(img, box: tuple[float, float, float, float]):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = resolve_box(box, w, h, anchor="center")
    return img[y0:y1, x0:x1]


def read_enemies(
    img,
    bank: IconBank | None,
    name_reader=None,
    *,
    portrait_boxes: tuple[tuple[float, float, float, float], ...] = ENEMY_PORTRAITS,
    name_boxes: tuple[tuple[float, float, float, float], ...] = ENEMY_NAMES,
) -> list[dict]:
    """从加载界面截图中按固定 0–4 物理槽位识别敌方英雄。

    每项固定结构：
        {"slot": 0..4, "hero_id": str | None, "confidence": float, "source": "portrait" | "name_ocr" | None}
    缺失槽位以 hero_id=None 占位，不丢弃、不前移。
    """
    n_slots = min(5, max(len(portrait_boxes), len(name_boxes), 5))
    empty = [
        {"slot": idx, "hero_id": None, "confidence": 0.0, "source": None}
        for idx in range(n_slots)
    ]
    if img is None or getattr(img, "size", 0) == 0:
        return empty
    slots: list[dict] = []
    for idx in range(n_slots):
        hid: str | None = None
        conf = 0.0
        src: str | None = None
        if bank is not None and idx < len(portrait_boxes):
            m = bank.classify(_crop(img, portrait_boxes[idx]))
            if m.sure and m.hero_id:
                hid = str(m.hero_id)
                conf = round(float(m.score), 3)
                src = "portrait"
        if hid is None and name_reader is not None and idx < len(name_boxes):
            raw = name_reader(_crop(img, name_boxes[idx]))
            if isinstance(raw, tuple) and len(raw) >= 2:
                cand_id, cand_conf = raw[0], raw[1]
                if cand_id:
                    hid = str(cand_id)
                    conf = round(float(cand_conf or 0.8), 3)
                    src = "name_ocr"
            elif raw:
                hid = str(raw)
                conf = 0.8
                src = "name_ocr"
        slots.append({
            "slot": idx,
            "hero_id": hid,
            "confidence": conf,
            "source": src,
        })
    return slots


def _normalize_frame_slots(frame_slots: list[dict] | list[str | None]) -> list[dict]:
    """兼容带 slot 的字典列表与固定长度 5 的 hero_id/None 位置列表，统一转为 0–4 物理槽位。"""
    out: list[dict] = [
        {"slot": i, "hero_id": None, "confidence": 0.0, "source": None}
        for i in range(5)
    ]
    if not frame_slots:
        return out
    for idx, item in enumerate(frame_slots):
        if isinstance(item, dict):
            slot = int(item.get("slot", idx))
            if not (0 <= slot < 5):
                continue
            hid = item.get("hero_id")
            out[slot] = {
                "slot": slot,
                "hero_id": str(hid) if hid else None,
                "confidence": round(float(item.get("confidence") or (0.9 if hid else 0.0)), 3),
                "source": item.get("source") if hid else None,
            }
        else:
            if idx >= 5:
                break
            hid = str(item) if item else None
            out[idx] = {
                "slot": idx,
                "hero_id": hid,
                "confidence": 0.9 if hid else 0.0,
                "source": "portrait" if hid else None,
            }
    return out


class LoadingTracker:
    """对局初期追踪加载界面敌方 5 人：按固定物理卡槽 0–4 投票；稳定锁定或超预算即冻结。"""

    def __init__(self, confirm_frames: int = 2, min_heroes: int = 3, max_attempts: int = 10):
        self.confirm_frames = max(1, int(confirm_frames))
        self.min_heroes = max(1, int(min_heroes))
        self.max_attempts = max(1, int(max_attempts))
        self._votes: list[Counter[str]] = [Counter() for _ in range(5)]
        self._slot_meta: list[dict[str, tuple[float, str]]] = [{} for _ in range(5)]
        self._hits = 0
        self._attempts = 0
        self._locked: list[str] | None = None
        self._locked_slots: list[dict] | None = None

    def reset(self) -> None:
        self._votes = [Counter() for _ in range(5)]
        self._slot_meta = [{} for _ in range(5)]
        self._hits = 0
        self._attempts = 0
        self._locked = None
        self._locked_slots = None

    @property
    def done(self) -> bool:
        return self._locked is not None or self._attempts >= self.max_attempts

    @property
    def heroes(self) -> list[str] | None:
        return list(self._locked) if self._locked is not None else None

    @property
    def slot_details(self) -> list[dict] | None:
        return [dict(s) for s in self._locked_slots] if self._locked_slots is not None else None

    def _finalize(self) -> tuple[list[str], list[dict]]:
        picked: list[str] = []
        details: list[dict] = []
        seen: set[str] = set()
        for slot_idx, bucket in enumerate(self._votes):
            meta = self._slot_meta[slot_idx]
            chosen = None
            ranked = sorted(
                bucket.items(),
                key=lambda kv: (-kv[1], -(meta.get(kv[0], (0.0, ""))[0])),
            )
            for hid, _votes in ranked:
                if hid not in seen:
                    seen.add(hid)
                    chosen = hid
                    break
            if chosen is not None:
                conf, src = meta.get(chosen, (0.9, "portrait"))
                picked.append(chosen)
                details.append({
                    "slot": slot_idx,
                    "hero_id": chosen,
                    "confidence": round(float(conf), 3),
                    "source": src or "portrait",
                })
            else:
                details.append({
                    "slot": slot_idx,
                    "hero_id": None,
                    "confidence": 0.0,
                    "source": None,
                })
        return picked, details

    def observe(self, frame_slots: list[dict] | list[str | None]) -> list[str] | None:
        """记录一帧按物理槽位对齐的识别结果；确认锁定时返回按槽位排序去重的敌方 ID 列表。"""
        if self._locked is not None:
            return list(self._locked)
        self._attempts += 1
        norm = _normalize_frame_slots(frame_slots)
        present_ids = {s["hero_id"] for s in norm if s["hero_id"]}
        if len(present_ids) < self.min_heroes:
            return None
        self._hits += 1
        for entry in norm:
            slot = entry["slot"]
            hid = entry["hero_id"]
            if not hid:
                continue
            self._votes[slot][hid] += 1
            prev_conf, _prev_src = self._slot_meta[slot].get(hid, (-1.0, ""))
            if entry["confidence"] >= prev_conf:
                self._slot_meta[slot][hid] = (entry["confidence"], entry["source"] or "portrait")

        if self._hits >= self.confirm_frames:
            picked, details = self._finalize()
            if len(picked) >= self.min_heroes:
                self._locked = picked
                self._locked_slots = details
                log.info("加载界面识别到敌方阵容：%s", picked)
                return list(self._locked)
        return None
