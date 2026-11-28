"""模块 B：局内装备商店识别与已购装备检测（离线 ItemIconBank 矩阵比对）。

性能与防干扰设计：
- 装备识别完全基于内置 item_icons.json 的 20×20 归一化 RGB 特征矩阵点乘（毫秒级，不调用 OCR）；
- 仅在商店锚点确认打开、且当前未出现海克斯三选一时扫描，避免与海克斯文字识别互相干扰；
- 商店网格与底部装备栏比例坐标集中在 ShopLayout，拿到不同分辨率/界面缩放实机截图后只需校准参数。
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from ..data.icons import bundled_icons

log = logging.getLogger(__name__)

REF_W, REF_H = 1920, 1080
SIDE = 20
SHIFTS = (-0.04, 0.0, 0.04)
MIN_SCORE = 0.78
MIN_MARGIN = 0.07
MIN_TEXTURE = 9.0


def _r(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    return (x0 / REF_W, y0 / REF_H, x1 / REF_W, y1 / REF_H)


@dataclass(frozen=True)
class ShopLayout:
    """商店与底部 6 格装备栏的窗口比例坐标（按国服实机 4K/1080p 校准，支持后续替换）。"""

    anchor_box: tuple[float, float, float, float]
    grid_boxes: tuple[tuple[float, float, float, float], ...]
    inventory_boxes: tuple[tuple[float, float, float, float], ...]
    grid_region: tuple[float, float, float, float] | None = None


def default_layout() -> ShopLayout:
    """按国服实机截图校准的 1920×1080 基准商店与底部 6 格装备栏布局。"""
    # 商店顶栏标签区：「推荐 | 所有物品 | 配装方案」
    anchor = _r(336, 70, 998, 124)
    # 商店主商品列表区域（用于滚动无关的动态行列网格检测）
    grid_region = _r(399, 227, 970, 772)
    # 静态网格兜底格子（1080p 基准：每格 38×38，列间距 55.5，行间距 75）
    grid = tuple(
        _r(413.5 + col * 55.5, 242 + row * 75, 451.5 + col * 55.5, 280 + row * 75)
        for row in range(3)
        for col in range(4)
    )
    # 底部 HUD 6 格已购装备栏（2×3，4K 实机 6/6 @ 0.93–0.97 校准）
    inv_xs = (1131.5, 1180.5, 1230.5)
    inv_ys = (948.5, 993.5)
    inv = tuple(
        _r(x, y, x + 40.0, y + 40.0)
        for y in inv_ys
        for x in inv_xs
    )
    return ShopLayout(anchor_box=anchor, grid_boxes=grid, inventory_boxes=inv, grid_region=grid_region)


DEFAULT_LAYOUT = default_layout()
SHOP_MARKERS = ("所有物品", "配装方案", "推荐", "商店", "装备", "所有装备", "shop", "items", "recommended")


def _square_feature(img: np.ndarray, inner: float = 0.78) -> np.ndarray | None:
    """方形装备图标 → 归一化 RGB 特征向量（裁去外圈金边/边框与冷却遮罩边缘）。"""
    if img is None or img.size == 0 or min(img.shape[:2]) < 8:
        return None
    h, w = img.shape[:2]
    s = min(h, w) * inner
    x0, y0 = int(round((w - s) / 2)), int(round((h - s) / 2))
    crop = img[y0:y0 + int(s), x0:x0 + int(s)]
    small = cv2.resize(crop, (SIDE, SIDE), interpolation=cv2.INTER_AREA).astype(np.float32)
    v = small.reshape(-1, 3)
    v = v - v.mean(axis=0, keepdims=True)
    v = v.ravel()
    norm = float(np.linalg.norm(v))
    if norm < 1e-3:
        return None
    return v / norm


def _flat(crop: np.ndarray) -> bool:
    if crop is None or crop.size == 0:
        return True
    h, w = crop.shape[:2]
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)[int(h * 0.15):int(h * 0.85), int(w * 0.15):int(w * 0.85)]
    return g.size == 0 or float(g.std()) < MIN_TEXTURE


@dataclass
class ItemMatch:
    item_id: str | None
    score: float
    second: float

    @property
    def sure(self) -> bool:
        return self.item_id is not None


class ItemIconBank:
    """离线装备图标向量库：毫秒级识别商店格子与底部装备栏里的装备 ID。"""

    def __init__(self, icons: dict[str, np.ndarray], *, min_score: float = MIN_SCORE, min_margin: float = MIN_MARGIN):
        ids: list[str] = []
        feats: list[np.ndarray] = []
        # 优先保留较短的标准装备 ID（如 2503），去掉与标准图标完全一致的斗魂/乱斗变体重复 ID（如 222503）
        ordered = sorted(icons.items(), key=lambda kv: (len(str(kv[0])), str(kv[0])))
        for iid, img in ordered:
            f = _square_feature(img)
            if f is None:
                continue
            if feats and float(np.max(np.stack(feats) @ f)) >= 0.995:
                continue
            ids.append(str(iid))
            feats.append(f)
        self.ids = ids
        self.min_score = min_score
        self.min_margin = min_margin
        self.mat = np.stack(feats) if feats else np.zeros((0, SIDE * SIDE * 3), np.float32)

    def __len__(self) -> int:
        return len(self.ids)

    def classify(self, crop: np.ndarray) -> ItemMatch:
        if not self.ids or _flat(crop):
            return ItemMatch(None, 0.0, 0.0)
        h, w = crop.shape[:2]
        variants = []
        base = _square_feature(crop)
        if base is not None:
            variants.append(base)
        s = int(round(min(h, w) * 0.78))
        step_x = max(1, int(round(w * 0.04)))
        step_y = max(1, int(round(h * 0.04)))
        cx0, cy0 = (w - s) // 2, (h - s) // 2
        for dy in (-step_y, 0, step_y):
            for dx in (-step_x, 0, step_x):
                x0, y0 = cx0 + dx, cy0 + dy
                x1, y1 = x0 + s, y0 + s
                if x0 < 0 or y0 < 0 or x1 > w or y1 > h:
                    continue
                f = _square_feature(crop[y0:y1, x0:x1], inner=1.0)
                if f is not None:
                    variants.append(f)
        if not variants:
            return ItemMatch(None, 0.0, 0.0)
        sims = (np.stack(variants) @ self.mat.T).max(axis=0)
        order = np.argsort(-sims)
        best = float(sims[order[0]])
        second = float(sims[order[1]]) if len(order) > 1 else 0.0
        iid = self.ids[order[0]] if best >= self.min_score and best - second >= self.min_margin else None
        return ItemMatch(iid, best, second)

    def classify_batch(self, crops: list[np.ndarray]) -> list[ItemMatch]:
        """批量识别整页装备格子：单次 BLAS 矩阵乘（~1–3ms），仅对边缘模糊格补跑 9 位移精检。"""
        if not self.ids or not crops:
            return [ItemMatch(None, 0.0, 0.0) for _ in crops]
        results: list[ItemMatch | None] = [None] * len(crops)
        valid_idx: list[int] = []
        feats: list[np.ndarray] = []
        for idx, crop in enumerate(crops):
            if _flat(crop):
                results[idx] = ItemMatch(None, 0.0, 0.0)
                continue
            f = _square_feature(crop)
            if f is None:
                results[idx] = ItemMatch(None, 0.0, 0.0)
                continue
            valid_idx.append(idx)
            feats.append(f)
        if feats:
            sims = np.stack(feats) @ self.mat.T  # (K, N_items)
            for row_i, idx in enumerate(valid_idx):
                row = sims[row_i]
                if len(row) >= 2:
                    top2 = np.argpartition(-row, 1)[:2]
                    if row[top2[1]] > row[top2[0]]:
                        top2 = top2[::-1]
                    best_i, sec_i = int(top2[0]), int(top2[1])
                    best, second = float(row[best_i]), float(row[sec_i])
                else:
                    best_i, best, second = 0, float(row[0]), 0.0
                if best >= self.min_score and best - second >= self.min_margin:
                    results[idx] = ItemMatch(self.ids[best_i], best, second)
                elif best >= 0.62:
                    # 仅对接近阈值的格子做 ±1px 位移精检（如带金星角标或边框微偏）
                    results[idx] = self.classify(crops[idx])
                else:
                    results[idx] = ItemMatch(None, best, second)
        return [r if r is not None else ItemMatch(None, 0.0, 0.0) for r in results]

    @classmethod
    def from_bundled(cls, cache_dir: Path | None = None, allowed_ids: set[str] | None = None) -> "ItemIconBank":
        """从内置 item_icons.json（优先叠加本地缓存目录）构建装备图标库，完全离线。"""
        icons: dict[str, np.ndarray] = {}
        raw_items = bundled_icons().get("item") or {}
        for iid, b64 in raw_items.items():
            sid = str(iid)
            if allowed_ids is not None and sid not in allowed_ids:
                continue
            try:
                img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
            except (ValueError, TypeError):
                img = None
            if img is not None:
                icons[sid] = img
        if cache_dir is not None and cache_dir.is_dir():
            for p in cache_dir.glob("*.png"):
                sid = p.stem
                if allowed_ids is not None and sid not in allowed_ids:
                    continue
                img = cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    icons[sid] = img
        return cls(icons)


def _crop(img, box: tuple[float, float, float, float]):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    return img[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]


def _pixel_box(box: tuple[float, float, float, float], w: int, h: int, origin: tuple[int, int]) -> tuple[int, int, int, int]:
    ox, oy = origin
    x0, y0, x1, y1 = box
    return (int(x0 * w) + ox, int(y0 * h) + oy, int(x1 * w) + ox, int(y1 * h) + oy)


def _looks_like_shop_chrome(img, anchor_box: tuple[float, float, float, float]) -> bool:
    """<0.3ms 快速外观初筛：国服商店顶栏为深蓝黑面板（亮度低且背景均匀），用于未开商店时零开销跳过。"""
    crop = _crop(img, anchor_box)
    if crop is None or crop.size == 0:
        return False
    # 降采样快速判断：商店顶栏中位像素为深蓝黑（B/G/R 均偏暗，且 B >= R）
    small = cv2.resize(crop, (48, 12), interpolation=cv2.INTER_AREA)
    med = np.median(small.reshape(-1, 3), axis=0)
    b, g, r = float(med[0]), float(med[1]), float(med[2])
    return max(b, g, r) <= 75.0 and b + 8.0 >= r


def detect_shop_grid(
    img,
    region: tuple[float, float, float, float],
) -> list[tuple[float, float, float, float]]:
    """滚动无关的 1D 边缘投影网格检测：在 1080p 归一化尺度下约 12ms 定位所有可见装备图标格。"""
    if img is None or getattr(img, "size", 0) == 0:
        return []
    h, w = img.shape[:2]
    sx0, sy0, sx1, sy1 = int(region[0] * w), int(region[1] * h), int(region[2] * w), int(region[3] * h)
    roi = img[sy0:sy1, sx0:sx1]
    if roi.size == 0 or min(roi.shape[:2]) < 40:
        return []
    scale = 1080.0 / float(h)
    sw, sh = max(1, int(round(roi.shape[1] * scale))), max(1, int(round(roi.shape[0] * scale)))
    small = cv2.resize(roi, (sw, sh), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))

    row_sig = (gx > 25).mean(axis=1).astype(np.float32)
    k_row = np.concatenate([np.full(10, -0.8), np.full(38, 1.0), np.full(10, -0.8)]).astype(np.float32)
    rresp = np.convolve(row_sig, k_row[::-1], mode="same")
    ys: list[int] = []
    for idx in np.argsort(-rresp):
        if rresp[idx] < 2.0:
            break
        if all(abs(int(idx) - y) >= 56 for y in ys):
            ys.append(int(idx))
    ys.sort()

    col_sig = (gy > 25).mean(axis=0).astype(np.float32)
    k_col = np.concatenate([np.full(6, -0.8), np.full(38, 1.0), np.full(6, -0.8)]).astype(np.float32)
    cresp = np.convolve(col_sig, k_col[::-1], mode="same")
    xs: list[int] = []
    for idx in np.argsort(-cresp):
        if cresp[idx] < 1.5:
            break
        if all(abs(int(idx) - x) >= 44 for x in xs):
            xs.append(int(idx))
    xs.sort()

    if not ys or not xs:
        return []
    half = 19.5
    boxes: list[tuple[float, float, float, float]] = []
    for cy in ys:
        for cx in xs:
            x0 = (cx - half) / scale + sx0
            y0 = (cy - half) / scale + sy0
            x1 = (cx + half) / scale + sx0
            y1 = (cy + half) / scale + sy0
            if x0 >= 0 and y0 >= 0 and x1 <= w and y1 <= h:
                boxes.append((x0 / w, y0 / h, x1 / w, y1 / h))
    return boxes


def is_shop_open(img, anchor_reader=None, layout: ShopLayout = DEFAULT_LAYOUT) -> bool:
    """判断商店窗口是否打开：有 anchor_reader 时用单行文字校验（约 10ms），否则交由深色顶栏初筛与格子命中数判断。"""
    if img is None or getattr(img, "size", 0) == 0:
        return False
    if anchor_reader is None:
        return _looks_like_shop_chrome(img, layout.anchor_box)
    txt, score = anchor_reader(_crop(img, layout.anchor_box))
    low = (txt or "").strip().lower()
    return float(score or 0.0) >= 0.55 and any(k in low for k in SHOP_MARKERS)


def _view_thumb(img, box: tuple[float, float, float, float], size: tuple[int, int]) -> np.ndarray | None:
    crop = _crop(img, box)
    if crop is None or crop.size == 0:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, size, interpolation=cv2.INTER_AREA)


class ShopViewCache:
    """商店分类页/滚动视图记忆缓存（LRU）：记住每个已看过的分类页装备坐标表，切回时 <1ms 直接跳出框。"""

    def __init__(self, max_views: int = 24, tol: float = 3.5):
        self.max_views = max_views
        self.tol = tol
        self._views: list[tuple[tuple[int, int, tuple[int, int]], np.ndarray, list[dict]]] = []
        self._inv_key: tuple[int, int] | None = None
        self._inv_thumb: np.ndarray | None = None
        self._inv_owned: list[str] | None = None
        self.hits = 0
        self.misses = 0

    def reset(self) -> None:
        self._views.clear()
        self._inv_key = None
        self._inv_thumb = None
        self._inv_owned = None

    def _fingerprint(self, img, layout: ShopLayout) -> np.ndarray | None:
        region = layout.grid_region or (0.20, 0.20, 0.52, 0.72)
        t_head = _view_thumb(img, (0.175, 0.065, 0.520, 0.215), (48, 16))
        t_grid = _view_thumb(img, region, (48, 36))
        if t_head is None or t_grid is None:
            return None
        return np.concatenate([t_head.ravel(), t_grid.ravel()]).astype(np.int16)

    def lookup_slots(self, img, origin: tuple[int, int], layout: ShopLayout) -> tuple[np.ndarray | None, list[dict] | None]:
        fp = self._fingerprint(img, layout)
        if fp is None:
            return None, None
        meta = (img.shape[1], img.shape[0], origin)
        for i, (m, saved_fp, slots) in enumerate(self._views):
            if m == meta and float(np.mean(np.abs(saved_fp - fp))) <= self.tol:
                self._views.append(self._views.pop(i))
                self.hits += 1
                return fp, [dict(s) for s in slots]
        self.misses += 1
        return fp, None

    def store_slots(self, img, origin: tuple[int, int], fp: np.ndarray | None, slots: list[dict]) -> None:
        if fp is None or not slots:
            return
        meta = (img.shape[1], img.shape[0], origin)
        self._views.append((meta, fp, [dict(s) for s in slots]))
        if len(self._views) > self.max_views:
            self._views.pop(0)

    def lookup_owned(self, img, layout: ShopLayout) -> tuple[np.ndarray | None, list[str] | None]:
        if not layout.inventory_boxes:
            return None, None
        xs = [b[0] for b in layout.inventory_boxes] + [b[2] for b in layout.inventory_boxes]
        ys = [b[1] for b in layout.inventory_boxes] + [b[3] for b in layout.inventory_boxes]
        thumb = _view_thumb(img, (min(xs), min(ys), max(xs), max(ys)), (36, 24))
        if thumb is None:
            return None, None
        fp = thumb.ravel().astype(np.int16)
        key = (img.shape[1], img.shape[0])
        if self._inv_key == key and self._inv_thumb is not None and self._inv_owned is not None:
            if float(np.mean(np.abs(self._inv_thumb - fp))) <= self.tol:
                return fp, list(self._inv_owned)
        return fp, None

    def store_owned(self, img, fp: np.ndarray | None, owned: list[str]) -> None:
        if fp is None:
            return
        self._inv_key = (img.shape[1], img.shape[0])
        self._inv_thumb = fp
        self._inv_owned = list(owned)


def read_shop(
    img,
    bank: ItemIconBank,
    origin: tuple[int, int] = (0, 0),
    *,
    layout: ShopLayout = DEFAULT_LAYOUT,
    anchor_reader=None,
    memo=None,
    view_cache: ShopViewCache | None = None,
    min_slots_without_anchor: int = 4,
) -> dict:
    """截取游戏客户区 → {"open": bool, "slots": [...], "owned_items": [...]}。

    slots 每项：{"slot": int, "item_id": str, "score": float, "box": (x0, y0, x1, y1)}（屏幕物理像素坐标）。
    """
    if img is None or getattr(img, "size", 0) == 0 or not len(bank):
        return {"open": False, "slots": [], "owned_items": []}
    if not is_shop_open(img, anchor_reader, layout):
        return {"open": False, "slots": [], "owned_items": []}

    h, w = img.shape[:2]

    def _scan_boxes(boxes: list[tuple[float, float, float, float]] | tuple[tuple[float, float, float, float], ...], prefix: str) -> list[dict]:
        crops = [_crop(img, rel) for rel in boxes]
        if memo is not None:
            matches = [memo((prefix, idx), c, bank.classify, lambda m: m.sure) for idx, c in enumerate(crops)]
        else:
            matches = bank.classify_batch(crops)
        found: list[dict] = []
        for idx, (rel, m) in enumerate(zip(boxes, matches)):
            if m.sure:
                found.append({
                    "slot": idx,
                    "item_id": m.item_id,
                    "score": round(float(m.score), 3),
                    "box": _pixel_box(rel, w, h, origin),
                })
        return found

    view_fp = None
    slots: list[dict] | None = None
    if view_cache is not None:
        view_fp, slots = view_cache.lookup_slots(img, origin, layout)
    if slots is None:
        slots = []
        if layout.grid_region is not None:
            dyn_boxes = detect_shop_grid(img, layout.grid_region)
            if dyn_boxes:
                slots = _scan_boxes(dyn_boxes, "shop_dyn")
        if len(slots) < 2 and layout.grid_boxes:
            slots = _scan_boxes(layout.grid_boxes, "shop_grid")
        if view_cache is not None and slots:
            view_cache.store_slots(img, origin, view_fp, slots)

    if anchor_reader is None and len(slots) < min_slots_without_anchor:
        return {"open": False, "slots": [], "owned_items": []}

    inv_fp = None
    owned: list[str] | None = None
    if view_cache is not None:
        inv_fp, owned = view_cache.lookup_owned(img, layout)
    if owned is None:
        owned = []
        seen_owned: set[str] = set()
        inv_crops = [_crop(img, rel) for rel in layout.inventory_boxes]
        inv_matches = (
            [memo(("shop_inv", idx), c, bank.classify, lambda m: m.sure) for idx, c in enumerate(inv_crops)]
            if memo is not None else bank.classify_batch(inv_crops)
        )
        for m in inv_matches:
            if m.sure and m.item_id not in seen_owned:
                seen_owned.add(m.item_id)
                owned.append(m.item_id)
        if view_cache is not None:
            view_cache.store_owned(img, inv_fp, owned)

    return {"open": True, "slots": slots, "owned_items": owned}
