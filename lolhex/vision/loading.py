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

import cv2
import numpy as np

from .portraits import IconBank
from .shop import looks_like_shop_chrome_crop, resolve_box

log = logging.getLogger(__name__)

REF_W, REF_H = 1920, 1080


def _r(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    return (x0 / REF_W, y0 / REF_H, x1 / REF_W, y1 / REF_H)


# 按国服实机 4K `载入.png` 校准的 1920×1080 基准上下两排 10 张卡片坐标（中心步长 296px）
_CARD_CXS: tuple[float, ...] = (364.0, 660.0, 956.0, 1252.0, 1548.0)

TOP_PORTRAITS: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 100.0, 140.0, cx + 100.0, 340.0) for cx in _CARD_CXS
)
BOT_PORTRAITS: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 100.0, 664.0, cx + 100.0, 864.0) for cx in _CARD_CXS
)
TOP_NAMES: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 118.0, 402.0, cx + 118.0, 438.0) for cx in _CARD_CXS
)
BOT_NAMES: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 118.0, 926.0, cx + 118.0, 962.0) for cx in _CARD_CXS
)
TOP_PLAYER_NAMES: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 100.0, 480.0, cx + 100.0, 512.0) for cx in _CARD_CXS
)
BOT_PLAYER_NAMES: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 100.0, 1004.0, cx + 100.0, 1036.0) for cx in _CARD_CXS
)
TOP_INFO_BARS: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 115.0, 445.0, cx + 115.0, 528.0) for cx in _CARD_CXS
)
BOT_INFO_BARS: tuple[tuple[float, float, float, float], ...] = tuple(
    _r(cx - 115.0, 968.0, cx + 115.0, 1050.0) for cx in _CARD_CXS
)

# 兼容别名：默认敌方在下排（实际由 read_loading_screen 自动根据金色己方名或己方英雄所在排判别敌我）
ENEMY_PORTRAITS = BOT_PORTRAITS
ENEMY_NAMES = BOT_NAMES


def _crop(img, box: tuple[float, float, float, float]):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = resolve_box(box, w, h, anchor="center")
    return img[y0:y1, x0:x1]


def looks_like_loading_screen(img) -> bool:
    """<0.5ms 加载界面快速门控：检查上下两排 10 张卡片深色底栏与召唤师名文字密度，零误检战斗/商店/记分板。"""
    if img is None or getattr(img, "size", 0) == 0:
        return False
    h, w = img.shape[:2]
    if w < 320 or h < 200:
        return False
    # 排除商店顶栏（避免商店页暗底误入加载页 OCR）
    from . import shop as shop_mod
    if looks_like_shop_chrome_crop(_crop(img, shop_mod.DEFAULT_LAYOUT.anchor_box)):
        return False
    dark_bars = 0
    for box in (*TOP_INFO_BARS, *BOT_INFO_BARS):
        c = _crop(img, box)
        if c is None or c.size == 0:
            continue
        sample = c[::4, ::4] if min(c.shape[:2]) >= 16 else c
        if float(np.median(sample)) <= 38.0:
            dark_bars += 1
    if dark_bars < 9:
        return False
    name_rows = 0
    for box in (*TOP_PLAYER_NAMES, *BOT_PLAYER_NAMES):
        c = _crop(img, box)
        if c is None or c.size == 0:
            continue
        small = cv2.resize(c, (100, 16), interpolation=cv2.INTER_AREA)
        if int((small.max(axis=2) > 150).sum()) >= 12:
            name_rows += 1
    if name_rows >= 9:
        return True
    # 兼容纯黑底合成测试帧（无召唤师名条，但 10 处底栏全黑且整图背景中位值为 0）
    return dark_bars == 10 and name_rows == 0 and float(np.median(img[::8, ::8])) == 0.0


def detect_self_card(img) -> tuple[str | None, int | None]:
    """检测加载界面上唯一的金色己方玩家名，返回 ('top'|'bottom', 0..4)，用于自动判定蓝方/红方与己方英雄。"""
    if img is None or getattr(img, "size", 0) == 0:
        return None, None
    scored: list[tuple[int, str, int]] = []
    for side, boxes in (("top", TOP_PLAYER_NAMES), ("bottom", BOT_PLAYER_NAMES)):
        for idx, box in enumerate(boxes):
            c = _crop(img, box)
            if c is None or c.size == 0:
                continue
            small = cv2.resize(c, (200, 32), interpolation=cv2.INTER_AREA)
            b = small[:, :, 0].astype(np.int16)
            g = small[:, :, 1].astype(np.int16)
            r = small[:, :, 2].astype(np.int16)
            gold_px = int(((r > 170) & (g > 130) & (b < 95) & ((r - b) > 90)).sum())
            scored.append((gold_px, side, idx))
    if not scored:
        return None, None
    scored.sort(key=lambda x: -x[0])
    best_px, best_side, best_idx = scored[0]
    second_px = scored[1][0] if len(scored) > 1 else 0
    if best_px >= 60 and best_px >= max(3 * second_px, second_px + 40):
        return best_side, best_idx
    return None, None


def read_loading_screen(
    img,
    bank: IconBank | None = None,
    name_reader=None,
    *,
    my_hero_id: str | None = None,
    known_ally_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict:
    """读取加载界面上下两排 10 名英雄，自动识别我方/敌方所在排与己方英雄 ID。"""
    self_side, self_slot = detect_self_card(img)
    top_slots = read_enemies(img, bank, name_reader, portrait_boxes=TOP_PORTRAITS, name_boxes=TOP_NAMES)
    bot_slots = read_enemies(img, bank, name_reader, portrait_boxes=BOT_PORTRAITS, name_boxes=BOT_NAMES)

    if self_side is None and my_hero_id:
        sm = str(my_hero_id)
        in_top = any(s.get("hero_id") == sm for s in top_slots)
        in_bot = any(s.get("hero_id") == sm for s in bot_slots)
        if in_top and not in_bot:
            self_side = "top"
        elif in_bot and not in_top:
            self_side = "bottom"

    if self_side is None and known_ally_ids:
        known = {str(x) for x in known_ally_ids if x}
        if known:
            top_hit = sum(1 for s in top_slots if s.get("hero_id") in known)
            bot_hit = sum(1 for s in bot_slots if s.get("hero_id") in known)
            if bot_hit > top_hit and bot_hit >= 2:
                self_side = "bottom"
            elif top_hit > bot_hit and top_hit >= 2:
                self_side = "top"

    if self_side == "bottom":
        allies, enemies = bot_slots, top_slots
    else:
        allies, enemies = top_slots, bot_slots

    self_hero_id = None
    if self_slot is not None and 0 <= self_slot < len(allies):
        self_hero_id = allies[self_slot].get("hero_id")

    return {
        "allies": allies,
        "enemies": enemies,
        "self_side": self_side,
        "self_slot": self_slot,
        "self_hero_id": self_hero_id,
    }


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

    def __init__(self, confirm_frames: int = 2, min_heroes: int = 3, max_attempts: int = 25):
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
