"""模块 B：局内装备商店识别与已购装备检测（离线 ItemIconBank 矩阵比对）。

性能与防干扰设计：
- 装备识别完全基于内置 item_icons.json 的 20×20 归一化 RGB 特征矩阵点乘（毫秒级，不调用 OCR）；
- 仅在商店锚点确认打开、且当前未出现海克斯三选一时扫描，避免与海克斯文字识别互相干扰；
- 商店网格与底部装备栏比例坐标集中在 ShopLayout，拿到不同分辨率/界面缩放实机截图后只需校准参数。
"""

from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from ..data.icons import bundled_icons
from .protocol import SlotHysteresis

log = logging.getLogger(__name__)

REF_W, REF_H = 1920, 1080
SHOP_REF_X, SHOP_REF_Y = 408.0, 78.0
SHOP_REF_W = 1042.0
CAT_REL_XS: tuple[float, ...] = (35.0, 78.0, 128.0, 171.0, 220.0, 266.0, 312.0, 359.0)
HUD_SCALE_CANDIDATES: tuple[float, ...] = (1.0, 0.92, 0.85, 0.78, 0.70, 0.62, 0.55)
CATEGORY_TABS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("popular", "热门"),
    ("fighter", "战士"),
    ("marksman", "射手"),
    ("assassin", "刺客"),
    ("mage", "法师"),
    ("tank", "坦克"),
    ("support", "辅助"),
)
CATEGORY_CN: dict[str, str] = dict(CATEGORY_TABS)
CATEGORY_INDEX: dict[str, int] = {code: idx for idx, (code, _cn) in enumerate(CATEGORY_TABS)}
SIDE = 20
SHIFTS = (-0.04, 0.0, 0.04)
MIN_SCORE = 0.76
MIN_MARGIN = 0.06
INV_FALLBACK_SCORE = 0.56
INV_FALLBACK_MARGIN = 0.16
MIN_TEXTURE = 9.0


def _r(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    return (x0 / REF_W, y0 / REF_H, x1 / REF_W, y1 / REF_H)


def ui_scale(w: int, h: int) -> float:
    """多纵横比统一缩放因子：16:9 与 21:9/32:9 按高度缩放，16:10/4:3 按 min(W/1920, H/1080) 防止越界。"""
    if w <= 0 or h <= 0:
        return 1.0
    return min(float(w) / REF_W, float(h) / REF_H)


def resolve_box(
    box: tuple[float, float, float, float],
    w: int,
    h: int,
    *,
    anchor: str = "center",
    hud_scale: float = 1.0,
) -> tuple[int, int, int, int]:
    """将 1920×1080 基准归一化框映射到任意分辨率/纵横比画布的局部像素坐标。

    - 16:9（1080p/2K/4K）且 hud_scale=1.0 时，所有锚点模式均与 `(x*w, y*h)` 数学恒等；
    - 21:9 / 32:9 超宽屏：水平以屏幕中心 `w/2` 对齐、按 `H/1080` 等比缩放；
    - 16:10 笔记本屏：按 `min(W/1920, H/1080)` 缩放，商店居中、底部装备栏贴底居中；
    - `anchor="bottom"` 支持 `hud_scale`（游戏内界面缩放），向底部中心 `(w/2, h)` 收缩。
    """
    x0, y0, x1, y1 = box
    if anchor == "raw":
        px0, py0, px1, py1 = x0 * w, y0 * h, x1 * w, y1 * h
    else:
        s = ui_scale(w, h)
        rx0, ry0, rx1, ry1 = x0 * REF_W, y0 * REF_H, x1 * REF_W, y1 * REF_H
        cx = w * 0.5
        if anchor == "bottom":
            eff = s * float(hud_scale)
            px0 = cx + (rx0 - REF_W * 0.5) * eff
            px1 = cx + (rx1 - REF_W * 0.5) * eff
            py0 = h - (REF_H - ry0) * eff
            py1 = h - (REF_H - ry1) * eff
        else:
            cy = h * 0.5
            px0 = cx + (rx0 - REF_W * 0.5) * s
            px1 = cx + (rx1 - REF_W * 0.5) * s
            py0 = cy + (ry0 - REF_H * 0.5) * s
            py1 = cy + (ry1 - REF_H * 0.5) * s
    ix0 = max(0, min(w, int(round(px0))))
    iy0 = max(0, min(h, int(round(py0))))
    ix1 = max(ix0, min(w, int(round(px1))))
    iy1 = max(iy0, min(h, int(round(py1))))
    return (ix0, iy0, ix1, iy1)


def pixel_box(
    box: tuple[float, float, float, float],
    w: int,
    h: int,
    origin: tuple[int, int] = (0, 0),
    *,
    anchor: str = "center",
    hud_scale: float = 1.0,
) -> tuple[int, int, int, int]:
    """将 1920×1080 基准归一化框转换为带窗口偏移的屏幕物理像素矩形。"""
    ox, oy = origin
    x0, y0, x1, y1 = resolve_box(box, w, h, anchor=anchor, hud_scale=hud_scale)
    return (x0 + ox, y0 + oy, x1 + ox, y1 + oy)


@dataclass(frozen=True)
class ShopLayout:
    """商店与底部 6 格装备栏的窗口比例坐标（按国服实机 4K/1080p 校准，支持后续替换）。"""

    anchor_box: tuple[float, float, float, float]
    grid_boxes: tuple[tuple[float, float, float, float], ...]
    inventory_boxes: tuple[tuple[float, float, float, float], ...]
    grid_region: tuple[float, float, float, float] | None = None
    recommended_boxes: tuple[tuple[float, float, float, float], ...] = ()
    popular_boxes: tuple[tuple[float, float, float, float], ...] = ()
    category_boxes: tuple[tuple[float, float, float, float], ...] = ()
    all_items_tab_box: tuple[float, float, float, float] | None = None
    shop_inventory_boxes: tuple[tuple[float, float, float, float], ...] = ()


def default_layout() -> ShopLayout:
    """按国服实机居中商店校准的 1920×1080 基准布局（左金边 x=408、顶金边 y=78，宽度 1042px）。"""
    # 商店顶栏标签区：「推荐 | 所有物品 | 配装方案」（覆盖默认居中与略左拖的商店窗口）
    anchor = _r(416, 80, 998, 126)
    all_items_tab = _r(SHOP_REF_X + 226.0, SHOP_REF_Y + 0.0, SHOP_REF_X + 446.0, SHOP_REF_Y + 48.0)
    # 「所有物品」页 8 个分类图标（全部/热门/战士/射手/刺客/法师/坦克/辅助，相对左金边实测 ±1px）
    cat_boxes = tuple(
        _r(SHOP_REF_X + rx - 18.0, SHOP_REF_Y + 108.0, SHOP_REF_X + rx + 18.0, SHOP_REF_Y + 144.0)
        for rx in CAT_REL_XS
    )
    # 商店主商品列表区域（用于滚动无关的动态行列网格检测，覆盖完整 10 列装备）
    grid_region = _r(SHOP_REF_X + 58.0, SHOP_REF_Y + 149.0, SHOP_REF_X + 644.0, SHOP_REF_Y + 706.0)
    # 静态网格兜底格子（1080p 基准：每格 38×38，列间距 55.5，行间距 75）
    grid = tuple(
        _r(SHOP_REF_X + 74.5 + col * 55.5, SHOP_REF_Y + 166.0 + row * 75.0,
           SHOP_REF_X + 112.5 + col * 55.5, SHOP_REF_Y + 204.0 + row * 75.0)
        for row in range(3)
        for col in range(4)
    )
    # 「推荐」页 3 张大推荐卡（实机 4K 校准：80×80，中心 x=526/725/924，y=348）
    rec_cards = tuple(_r(xc - 40.0, 348.0 - 40.0, xc + 40.0, 348.0 + 40.0) for xc in (526.0, 725.0, 924.0))
    # 「推荐」页底部「常规配装」9 格横排（实机 4K 校准：40×40，x=454..986 步长 66.5px，y=712.5）
    pop_row = tuple(_r(454.0 + k * 66.5 - 20.0, 712.5 - 20.0, 454.0 + k * 66.5 + 20.0, 712.5 + 20.0) for k in range(9))
    # 商店左下侧常驻 6 格「已拥有」装备栏（2×3，4 张 4K 实机 17/17 @ 0.91–0.988 精校；无死亡灰化/冷却遮罩/HUD 缩放干扰）
    shop_inv = tuple(
        _r(
            SHOP_REF_X - 162.5 + col * 37.0,
            SHOP_REF_Y + 648.0 + row * 37.5,
            SHOP_REF_X - 162.5 + col * 37.0 + 31.0,
            SHOP_REF_Y + 648.0 + row * 37.5 + 31.0,
        )
        for row in range(2)
        for col in range(3)
    )
    # 底部 HUD 6 格已购装备栏（2×3，按多张 4K 实机 6/6 @ 0.91–0.96 精校，列步长 49px）
    inv_xs = (1130.5, 1179.5, 1228.5)
    inv_ys = (947.5, 994.5)
    inv = tuple(
        _r(x, y, x + 40.0, y + 40.0)
        for y in inv_ys
        for x in inv_xs
    )
    return ShopLayout(
        anchor_box=anchor,
        grid_boxes=grid,
        inventory_boxes=inv,
        grid_region=grid_region,
        recommended_boxes=rec_cards,
        popular_boxes=pop_row,
        category_boxes=cat_boxes,
        all_items_tab_box=all_items_tab,
        shop_inventory_boxes=shop_inv,
    )


def _shift_box(box: tuple[float, float, float, float], dx_rel: float, dy_rel: float) -> tuple[float, float, float, float]:
    x0 = max(0.0, min(1.0, box[0] + dx_rel))
    y0 = max(0.0, min(1.0, box[1] + dy_rel))
    x1 = max(x0, min(1.0, box[2] + dx_rel))
    y1 = max(y0, min(1.0, box[3] + dy_rel))
    return (x0, y0, x1, y1)


def shift_layout(layout: ShopLayout, dx_ref: float, dy_ref: float) -> ShopLayout:
    """将商店窗口内部坐标按 1080p 基准偏移量 (dx_ref, dy_ref) 平移（底部 6 格背包坐标不变）。"""
    if abs(dx_ref) < 1.5 and abs(dy_ref) < 1.5:
        return layout
    dx_rel = dx_ref / REF_W
    dy_rel = dy_ref / REF_H
    return ShopLayout(
        anchor_box=_shift_box(layout.anchor_box, dx_rel, dy_rel),
        grid_boxes=tuple(_shift_box(b, dx_rel, dy_rel) for b in layout.grid_boxes),
        inventory_boxes=layout.inventory_boxes,
        grid_region=_shift_box(layout.grid_region, dx_rel, dy_rel) if layout.grid_region is not None else None,
        recommended_boxes=tuple(_shift_box(b, dx_rel, dy_rel) for b in layout.recommended_boxes),
        popular_boxes=tuple(_shift_box(b, dx_rel, dy_rel) for b in layout.popular_boxes),
        category_boxes=tuple(_shift_box(b, dx_rel, dy_rel) for b in layout.category_boxes),
        all_items_tab_box=_shift_box(layout.all_items_tab_box, dx_rel, dy_rel) if layout.all_items_tab_box is not None else None,
        shop_inventory_boxes=tuple(_shift_box(b, dx_rel, dy_rel) for b in layout.shop_inventory_boxes),
    )


def detect_shop_offset(img) -> tuple[float, float]:
    """<0.8ms 动态检测商店金边实际位置，返回相对默认居中商店 (408, 78) 的 1080p 基准偏移 (dx, dy)。

    无论玩家将商店拖偏到屏幕何处，只要检测到左右金边（间距 ~1042px）与顶金边即自动对齐；
    合成测试图或无金边帧返回 (0.0, 0.0) 保持默认布局。
    """
    if img is None or getattr(img, "size", 0) == 0:
        return (0.0, 0.0)
    h, w = img.shape[:2]
    if w < 320 or h < 200:
        return (0.0, 0.0)
    s = ui_scale(w, h)
    # 将居中 1920×1080 等效画布缩到 1/2（960×540）以极低开销定位金边
    rx0, ry0, rx1, ry1 = resolve_box((0.0, 0.0, 1.0, 1.0), w, h, anchor="center")
    canvas = img[ry0:ry1, rx0:rx1]
    if canvas.size == 0 or s <= 0:
        return (0.0, 0.0)
    hw, hh = 960, 540
    small = cv2.resize(canvas, (hw, hh), interpolation=cv2.INTER_AREA)
    b = small[:, :, 0].astype(np.int16)
    g = small[:, :, 1].astype(np.int16)
    r = small[:, :, 2].astype(np.int16)
    gold = (r > 65) & (g > 50) & ((r - b) > 22)

    # 垂直金边：y in [60..370]（1080p: 120..740），左边界搜索 x in [60..330]（1080p: 120..660）
    v_band = gold[60:370, :]
    v_counts = v_band.sum(axis=0)
    left_slice = v_counts[60:330]
    if left_slice.size == 0:
        return (0.0, 0.0)
    lx_half = 60 + int(np.argmax(left_slice))
    if int(v_counts[lx_half]) < 55:
        return (0.0, 0.0)

    # 验证右侧对称金边在 lx + 1042/2 (±22px) 处同样存在，彻底避免战局暖色误匹配
    rx_lo = min(hw - 1, lx_half + 505)
    rx_hi = min(hw, lx_half + 540)
    if rx_hi <= rx_lo:
        return (0.0, 0.0)
    right_slice = v_counts[rx_lo:rx_hi]
    rx_half = rx_lo + int(np.argmax(right_slice))
    if int(v_counts[rx_half]) < 55:
        return (0.0, 0.0)

    # 顶金边：y in [12..100]（1080p: 24..200）跨 [lx_half, rx_half]
    h_counts = gold[12:100, lx_half:rx_half].sum(axis=1)
    if h_counts.size == 0:
        return (0.0, 0.0)
    ty_half = 12 + int(np.argmax(h_counts))
    if int(h_counts[ty_half - 12]) < int((rx_half - lx_half) * 0.25):
        return (0.0, 0.0)

    x_left = lx_half * 2.0
    y_top = ty_half * 2.0
    dx = x_left - SHOP_REF_X
    dy = y_top - SHOP_REF_Y
    if abs(dx) > 360.0 or abs(dy) > 160.0:
        return (0.0, 0.0)
    return (dx, dy)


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

    def __init__(
        self,
        icons: dict[str, np.ndarray],
        *,
        min_score: float = MIN_SCORE,
        min_margin: float = MIN_MARGIN,
        preferred_ids: set[str] | None = None,
    ):
        ids: list[str] = []
        feats: list[np.ndarray] = []
        pref = {str(x) for x in (preferred_ids or ())}
        # 优先保留当前模式统计表（item_metadata）中实际使用的装备 ID（如大乱斗 126697 狂妄、123430 毁坏仪式），
        # 其次保留较短标准 ID，避免同图标峡谷旧 ID（如 6697/3430）把大乱斗核心 ID 去重删掉。
        ordered = sorted(icons.items(), key=lambda kv: (0 if str(kv[0]) in pref else 1, len(str(kv[0])), str(kv[0])))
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

    def _accept(self, best: float, second: float, *, overlay_fallback: bool = False) -> bool:
        if best >= self.min_score and best - second >= self.min_margin:
            return True
        if overlay_fallback and best >= INV_FALLBACK_SCORE and best - second >= INV_FALLBACK_MARGIN:
            return True
        return False

    def classify(self, crop: np.ndarray, *, overlay_fallback: bool = False) -> ItemMatch:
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
        iid = self.ids[order[0]] if self._accept(best, second, overlay_fallback=overlay_fallback) else None
        return ItemMatch(iid, best, second)

    def classify_batch(self, crops: list[np.ndarray], *, overlay_fallback: bool = False) -> list[ItemMatch]:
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
            refine_floor = 0.35 if overlay_fallback else 0.38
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
                if self._accept(best, second, overlay_fallback=overlay_fallback):
                    results[idx] = ItemMatch(self.ids[best_i], best, second)
                elif best >= refine_floor:
                    # 对暗灰/买不起、带冷却/层数角标或微偏移边框的格子做 ±1px 9 位移精检
                    results[idx] = self.classify(crops[idx], overlay_fallback=overlay_fallback)
                else:
                    results[idx] = ItemMatch(None, best, second)
        return [r if r is not None else ItemMatch(None, 0.0, 0.0) for r in results]

    @classmethod
    def from_bundled(
        cls,
        cache_dir: Path | None = None,
        allowed_ids: set[str] | None = None,
        *,
        preferred_ids: set[str] | None = None,
    ) -> "ItemIconBank":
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
        return cls(icons, preferred_ids=preferred_ids)


def _crop(img, box: tuple[float, float, float, float], *, anchor: str = "center", hud_scale: float = 1.0):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = resolve_box(box, w, h, anchor=anchor, hud_scale=hud_scale)
    return img[y0:y1, x0:x1]


def _pixel_box(
    box: tuple[float, float, float, float],
    w: int,
    h: int,
    origin: tuple[int, int],
    *,
    anchor: str = "center",
    hud_scale: float = 1.0,
) -> tuple[int, int, int, int]:
    return pixel_box(box, w, h, origin, anchor=anchor, hud_scale=hud_scale)


def looks_like_shop_chrome_crop(crop) -> bool:
    """<0.3ms 商店顶栏外观初筛（兼容 SDR 与 Windows HDR 泛白帧，拒绝暗地面与海克斯三选一背景）。

    - SDR 深青蓝面板：中位亮度 <= 85，显著青蓝偏色（B - R >= 18）且均匀（MAD <= 12），
      或极平纯色冷暗面板（B - R >= 8、MAD <= 3、std <= 4），彻底拒掉大乱斗暗灰地面（B - R ≈ 10–13、std >= 11）；
    - HDR（OLED / Mini-LED GDI 截屏泛灰抬升）：中灰蓝低纹理面板（中位亮度 <= 165、冷色调 B + 6 >= R、
      通道差温和 |B - G| <= 28，且原图抽样灰度标准差 <= 42、中位绝对偏差 MAD <= 16，拒掉高纹理战局与亮白画面）。
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return False
    small = cv2.resize(crop, (48, 12), interpolation=cv2.INTER_AREA)
    med = np.median(small.reshape(-1, 3), axis=0)
    b, g, r = float(med[0]), float(med[1]), float(med[2])
    lum_max = max(b, g, r)
    if lum_max > 165.0:
        return False
    sample = crop[::2, ::2] if min(crop.shape[:2]) >= 16 else crop
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY).astype(np.float32)
    g_med = float(np.median(gray))
    mad = float(np.median(np.abs(gray - g_med)))
    std = float(gray.std())
    if lum_max <= 85.0:
        if b - r >= 18.0 and mad <= 12.0:
            return True
        return b - r >= 8.0 and mad <= 3.0 and std <= 4.0
    if b + 6.0 >= r and abs(b - g) <= 28.0:
        return std <= 42.0 and mad <= 16.0
    return False


def anchor_fingerprint(crop) -> np.ndarray | None:
    """<0.05ms 商店顶栏缩略指纹（48×12 BGR int16），用于已开店时的极速关店探针防误判。"""
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    return cv2.resize(crop, (48, 12), interpolation=cv2.INTER_AREA).astype(np.int16)


def anchor_matches_fingerprint(
    crop,
    ref_fp: np.ndarray | None,
    *,
    max_mad: float = 20.0,
    max_changed_ratio: float = 0.48,
) -> bool:
    """判断当前顶栏条带是否仍与已开商店顶栏一致（切页签/买装备仅变局部 <20%，按 P 关店整条剧变）。"""
    if ref_fp is None:
        return True
    cur_fp = anchor_fingerprint(crop)
    if cur_fp is None or cur_fp.shape != ref_fp.shape:
        return False
    px_diff = np.abs(cur_fp - ref_fp).mean(axis=2)
    mad = float(px_diff.mean())
    changed_ratio = float(np.mean(px_diff > 24.0))
    return mad <= max_mad and changed_ratio <= max_changed_ratio


def _looks_like_shop_chrome(img, anchor_box: tuple[float, float, float, float]) -> bool:
    """<0.3ms 快速外观初筛：用于未开商店时零开销跳过。"""
    return looks_like_shop_chrome_crop(_crop(img, anchor_box, anchor="center"))


def detect_shop_grid(
    img,
    region: tuple[float, float, float, float],
) -> list[tuple[float, float, float, float]]:
    """滚动无关的 1D 边缘投影网格检测：支持 16:9 / 16:10 / 21:9 / 32:9，在 1080p 归一化尺度下约 12ms 定位可见装备格。"""
    if img is None or getattr(img, "size", 0) == 0:
        return []
    h, w = img.shape[:2]
    sx0, sy0, sx1, sy1 = resolve_box(region, w, h, anchor="center")
    roi = img[sy0:sy1, sx0:sx1]
    if roi.size == 0 or min(roi.shape[:2]) < 40:
        return []
    scale = 1.0 / max(0.25, ui_scale(w, h))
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
    """判断商店窗口是否打开：有 anchor_reader 时用单行文字校验（约 10ms），否则交由深色/HDR顶栏初筛与格子命中数判断。"""
    if img is None or getattr(img, "size", 0) == 0:
        return False
    if anchor_reader is None:
        return _looks_like_shop_chrome(img, layout.anchor_box)
    txt, score = anchor_reader(_crop(img, layout.anchor_box, anchor="center"))
    low = (txt or "").strip().lower()
    return float(score or 0.0) >= 0.55 and any(k in low for k in SHOP_MARKERS)


def _view_thumb(
    img,
    box: tuple[float, float, float, float],
    size: tuple[int, int],
    *,
    anchor: str = "center",
    hud_scale: float = 1.0,
) -> np.ndarray | None:
    crop = _crop(img, box, anchor=anchor, hud_scale=hud_scale)
    if crop is None or crop.size == 0:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, size, interpolation=cv2.INTER_AREA)


def infer_item_category(types: list[str] | tuple[str, ...] | None) -> str:
    """根据装备属性 types 反推在商店「所有物品」中最快找到它的分类（fighter/marksman/assassin/mage/tank/support/all）。"""
    t = set(types or ())
    if not t:
        return "all"
    if "Boots" in t:
        return "all"
    if "ManaRegen" in t and not (t & {"Damage", "CriticalStrike", "ArmorPenetration"}) and ("SpellDamage" in t or "AbilityHaste" in t or "HealthRegen" in t):
        return "support"
    if "SpellDamage" in t or "MagicPenetration" in t:
        return "mage"
    if "ArmorPenetration" in t and "CriticalStrike" not in t and "Health" not in t:
        return "assassin"
    if "CriticalStrike" in t or ("AttackSpeed" in t and "Damage" in t and "Health" not in t):
        return "marksman"
    if "Damage" in t:
        return "fighter"
    if t & {"Armor", "SpellBlock", "Health"}:
        return "tank"
    return "all"


def detect_active_category(img, layout: ShopLayout = DEFAULT_LAYOUT) -> tuple[str | None, int | None]:
    """<0.1ms 读取商店「所有物品」当前高亮的分类图标（按图标亮度 + 下方金色激活横条综合判定）。"""
    if img is None or getattr(img, "size", 0) == 0 or len(layout.category_boxes) != len(CATEGORY_TABS):
        return None, None
    scores: list[float] = []
    for box in layout.category_boxes:
        icon = _crop(img, box, anchor="center")
        if icon is None or icon.size == 0:
            scores.append(0.0)
            continue
        bright = float(cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY).mean())
        # 实测激活金色横条位于图标底边下方 +2..+12px（1080p 基准：y_top+146..156）
        bar_box = (box[0], min(1.0, box[3] + 2.0 / REF_H), box[2], min(1.0, box[3] + 12.0 / REF_H))
        bar = _crop(img, bar_box, anchor="center")
        gold = 0.0
        if bar is not None and bar.size > 0:
            gold = float(np.maximum(0.0, bar[:, :, 2].astype(np.float32) + bar[:, :, 1].astype(np.float32) - 1.5 * bar[:, :, 0].astype(np.float32)).mean())
        scores.append(bright + 0.55 * gold)
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    if len(order) >= 2 and scores[order[0]] >= 55.0 and scores[order[0]] - scores[order[1]] >= 8.0:
        idx = order[0]
        return CATEGORY_TABS[idx][0], idx
    return None, None


class ShopViewCache:
    """商店分类页/滚动视图记忆缓存（LRU）+ 本局 HUD 缩放记忆 + 公共 N 帧防闪烁滞回器。"""

    def __init__(self, max_views: int = 24, tol: float = 3.5, hold_misses: int = 2):
        self.max_views = max_views
        self.tol = tol
        self.hold_misses = hold_misses
        self._views: list[tuple[tuple[int, int, tuple[int, int]], np.ndarray, list[dict]]] = []
        self._inv_key: tuple[int, int, float] | None = None
        self._inv_thumb: np.ndarray | None = None
        self._inv_owned: list[str] | None = None
        self._inv_meta: dict | None = None
        self._hysteresis = SlotHysteresis(hold_misses=hold_misses)
        self.hud_scale: float = 1.0
        self.hud_scale_locked: bool = False
        self.hits = 0
        self.misses = 0

    def reset(self) -> None:
        self._views.clear()
        self._inv_key = None
        self._inv_thumb = None
        self._inv_owned = None
        self._inv_meta = None
        self._hysteresis.clear()
        self.hud_scale = 1.0
        self.hud_scale_locked = False

    def clear_live(self) -> None:
        """商店关闭或连续低质量超窗时清掉跨帧滞回，但保留本局已学过的各分类视图缓存与 HUD 缩放。"""
        self._hysteresis.clear()

    @property
    def has_live_slots(self) -> bool:
        return self._hysteresis.has_slots

    @property
    def degraded_streak(self) -> int:
        return self._hysteresis.degraded_streak

    @property
    def live_ctx(self) -> tuple | None:
        return self._hysteresis.ctx

    def stabilize_slots(self, ctx: tuple, slots: list[dict], *, degraded: bool = False) -> list[dict]:
        """同一商店页签/分类下的 N 帧防抖滞回：鼠标悬停或提示浮层遮住格子时不闪烁。"""
        return self._hysteresis.update(ctx, slots, degraded=degraded)

    def _fingerprint(self, img, layout: ShopLayout) -> np.ndarray | None:
        region = layout.grid_region or (0.20, 0.20, 0.52, 0.72)
        t_head = _view_thumb(img, (0.175, 0.065, 0.520, 0.215), (48, 16), anchor="center")
        t_grid = _view_thumb(img, region, (48, 36), anchor="center")
        if t_head is None or t_grid is None:
            return None
        return np.concatenate([t_head.ravel(), t_grid.ravel()]).astype(np.int16)

    def lookup_slots(self, img, origin: tuple[int, int], layout: ShopLayout) -> tuple[np.ndarray | None, list[dict] | None]:
        fp = self._fingerprint(img, layout)
        if fp is None:
            return None, None
        meta = (img.shape[1], img.shape[0], origin)
        for i, (m, saved_fp, slots) in enumerate(self._views):
            if m == meta:
                diff = np.abs(saved_fp - fp)
                if float(np.mean(diff)) <= self.tol and float(np.percentile(diff, 99)) <= 18.0:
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

    def lookup_owned(
        self,
        img,
        layout: ShopLayout,
        *,
        frame_size: tuple[int, int] | None = None,
        crop_origin: tuple[int, int] = (0, 0),
    ) -> tuple[np.ndarray | None, list[str] | None, dict | None]:
        if not layout.inventory_boxes:
            return None, None, None
        xs = [b[0] for b in layout.inventory_boxes] + [b[2] for b in layout.inventory_boxes]
        ys = [b[1] for b in layout.inventory_boxes] + [b[3] for b in layout.inventory_boxes]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        if frame_size is not None:
            fw, fh = frame_size
            x0, y0, x1, y1 = resolve_box(bbox, fw, fh, anchor="bottom", hud_scale=self.hud_scale)
            ox, oy = crop_origin
            ih, iw = img.shape[:2]
            cx0, cy0 = max(0, x0 - ox), max(0, y0 - oy)
            cx1, cy1 = min(iw, x1 - ox), min(ih, y1 - oy)
            crop = img[cy0:cy1, cx0:cx1]
            thumb = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (36, 24), interpolation=cv2.INTER_AREA) if crop.size else None
            key = (fw, fh, round(self.hud_scale, 3))
        else:
            thumb = _view_thumb(img, bbox, (36, 24), anchor="bottom", hud_scale=self.hud_scale)
            key = (img.shape[1], img.shape[0], round(self.hud_scale, 3))
        if thumb is None:
            return None, None, None
        fp = thumb.ravel().astype(np.int16)
        if self._inv_key == key and self._inv_thumb is not None and self._inv_owned is not None:
            if float(np.mean(np.abs(self._inv_thumb - fp))) <= self.tol:
                return fp, list(self._inv_owned), (dict(self._inv_meta) if self._inv_meta else None)
        return fp, None, None

    def store_owned(
        self,
        img,
        fp: np.ndarray | None,
        owned: list[str],
        meta: dict | None = None,
        *,
        frame_size: tuple[int, int] | None = None,
    ) -> None:
        if fp is None:
            return
        fw, fh = frame_size if frame_size is not None else (img.shape[1], img.shape[0])
        self._inv_key = (fw, fh, round(self.hud_scale, 3))
        self._inv_thumb = fp
        self._inv_owned = list(owned)
        self._inv_meta = dict(meta) if meta is not None else None


def inventory_strip_rect(
    w: int,
    h: int,
    origin: tuple[int, int] = (0, 0),
    layout: ShopLayout = DEFAULT_LAYOUT,
) -> tuple[int, int, int, int]:
    """返回覆盖 0.55–1.0 全档位 HUD 缩放的底部 6 格装备栏最小屏幕矩形 (x0, y0, x1, y1)。"""
    if not layout.inventory_boxes or w <= 0 or h <= 0:
        return (origin[0], origin[1], origin[0], origin[1])
    x0s, y0s, x1s, y1s = [], [], [], []
    for scale in (HUD_SCALE_CANDIDATES[0], HUD_SCALE_CANDIDATES[-1]):
        for rel in layout.inventory_boxes:
            bx0, by0, bx1, by1 = resolve_box(rel, w, h, anchor="bottom", hud_scale=scale)
            x0s.append(bx0)
            y0s.append(by0)
            x1s.append(bx1)
            y1s.append(by1)
    pad = max(4, int(round(4 * ui_scale(w, h))))
    ox, oy = origin
    lx0 = max(0, min(x0s) - pad)
    ly0 = max(0, min(y0s) - pad)
    lx1 = min(w, max(x1s) + pad)
    ly1 = min(h, max(y1s) + pad)
    return (lx0 + ox, ly0 + oy, lx1 + ox, ly1 + oy)


def _crop_inventory_box(
    img,
    rel: tuple[float, float, float, float],
    hud_scale: float,
    *,
    frame_size: tuple[int, int] | None = None,
    crop_origin: tuple[int, int] = (0, 0),
):
    if frame_size is None:
        return _crop(img, rel, anchor="bottom", hud_scale=hud_scale)
    fw, fh = frame_size
    x0, y0, x1, y1 = resolve_box(rel, fw, fh, anchor="bottom", hud_scale=hud_scale)
    ox, oy = crop_origin
    ih, iw = img.shape[:2]
    cx0, cy0 = max(0, x0 - ox), max(0, y0 - oy)
    cx1, cy1 = min(iw, x1 - ox), min(ih, y1 - oy)
    return img[cy0:cy1, cx0:cx1]


def _match_inventory_detail(
    img,
    bank: ItemIconBank,
    inventory_boxes: tuple[tuple[float, float, float, float], ...],
    hud_scale: float,
    memo=None,
    *,
    frame_size: tuple[int, int] | None = None,
    crop_origin: tuple[int, int] = (0, 0),
) -> tuple[list[str], list[float], list[int], dict[int, str], list[int]]:
    inv_crops = [
        _crop_inventory_box(img, rel, hud_scale, frame_size=frame_size, crop_origin=crop_origin)
        for rel in inventory_boxes
    ]
    # 底部装备栏只有 6 格：对每个非空格子直接跑 9 位移精检 + 角标容错（总耗时 <0.6ms），避免微偏或暗化跳过精检
    if memo is not None:
        inv_matches = [
            memo(("shop_inv", round(hud_scale, 2), idx), c, lambda x: bank.classify(x, overlay_fallback=True), lambda m: m.sure)
            for idx, c in enumerate(inv_crops)
        ]
    else:
        inv_matches = [bank.classify(c, overlay_fallback=True) for c in inv_crops]
    owned: list[str] = []
    scores: list[float] = []
    missing_slots: list[int] = []
    slot_items: dict[int, str] = {}
    occluded_slots: list[int] = []
    seen_owned: set[str] = set()
    for idx, (c, m) in enumerate(zip(inv_crops, inv_matches)):
        if m.sure and m.item_id is not None:
            slot_items[idx] = str(m.item_id)
            if m.item_id not in seen_owned:
                seen_owned.add(m.item_id)
                owned.append(m.item_id)
                scores.append(round(float(m.score), 3))
        else:
            missing_slots.append(idx)
            # 格子非空（有纹理，说明装着主动冷却/死亡变暗/数字遮罩的装备）但本帧未识别
            if not _flat(c):
                occluded_slots.append(idx)
    return owned, scores, missing_slots, slot_items, occluded_slots


def _match_inventory_at_scale(
    img,
    bank: ItemIconBank,
    inventory_boxes: tuple[tuple[float, float, float, float], ...],
    hud_scale: float,
    memo=None,
) -> list[str]:
    owned, _scores, _missing, _slots, _occluded = _match_inventory_detail(img, bank, inventory_boxes, hud_scale, memo=memo)
    return owned


def _inventory_slots_look_empty(
    img,
    inventory_boxes: tuple[tuple[float, float, float, float], ...],
    hud_scale: float,
    *,
    frame_size: tuple[int, int] | None = None,
    crop_origin: tuple[int, int] = (0, 0),
) -> bool:
    """快速检查默认 HUD 缩放下的 6 个装备槽是否全是均匀暗底空槽（<0.1ms），避免开局空背包时每帧暴力扫 5 档缩放。"""
    if not inventory_boxes:
        return False
    checked = 0
    for rel in inventory_boxes:
        c = _crop_inventory_box(img, rel, hud_scale, frame_size=frame_size, crop_origin=crop_origin)
        if c is None or getattr(c, "size", 0) == 0:
            continue
        checked += 1
        # 空装备槽为极暗、低纹理的底格；只要有任一格纹理标准差 >= 14 或均值亮度 >= 52，就可能放着装备（或缩放偏了）
        if float(c.std()) >= 14.0 or float(c.mean()) >= 52.0:
            return False
    return checked >= 3


def read_inventory(
    img,
    bank: ItemIconBank,
    *,
    layout: ShopLayout = DEFAULT_LAYOUT,
    memo=None,
    view_cache: ShopViewCache | None = None,
    hud_scale: float | None = None,
    frame_size: tuple[int, int] | None = None,
    crop_origin: tuple[int, int] = (0, 0),
    skip_scale_search: bool = False,
) -> dict:
    """独立识别屏幕底部 6 格已购装备栏（支持全帧或底部局部条带截图，与商店是否打开无关）。"""
    t0 = time.perf_counter()
    if img is None or getattr(img, "size", 0) == 0 or not len(bank) or not layout.inventory_boxes:
        return {
            "items": [],
            "scores": [],
            "missing_slots": list(range(len(layout.inventory_boxes) or 6)),
            "slot_items": {},
            "occluded_slots": [],
            "confidence": 0.0,
            "hud_scale": round(float(hud_scale or 1.0), 2),
            "timing_ms": 0.0,
        }
    inv_fp = None
    owned: list[str] | None = None
    inv_meta: dict | None = None
    active_hud_scale = hud_scale if hud_scale is not None else (view_cache.hud_scale if view_cache is not None else 1.0)
    if view_cache is not None and hud_scale is None:
        inv_fp, owned, inv_meta = view_cache.lookup_owned(img, layout, frame_size=frame_size, crop_origin=crop_origin)
    if owned is None:
        owned, scores, missing_slots, slot_items, occluded_slots = _match_inventory_detail(
            img,
            bank,
            layout.inventory_boxes,
            active_hud_scale,
            memo=memo,
            frame_size=frame_size,
            crop_origin=crop_origin,
        )
        # 多档 HUD 缩放自校准：若默认 1.0 未扫到已购装备且本局尚未锁定缩放档位，单批补探其余档位
        # 若 2999 实时接口已明确当前 0 件装备，或默认槽位全为均匀暗底空槽，则直接跳过 30 次冗余匹配以加速前期开店
        if (
            not owned
            and not skip_scale_search
            and hud_scale is None
            and layout.inventory_boxes
            and (view_cache is None or not view_cache.hud_scale_locked)
            and not _inventory_slots_look_empty(
                img,
                layout.inventory_boxes,
                active_hud_scale,
                frame_size=frame_size,
                crop_origin=crop_origin,
            )
        ):
            for cand in HUD_SCALE_CANDIDATES:
                if abs(cand - active_hud_scale) < 0.02:
                    continue
                alt, alt_scores, alt_missing, alt_slots, alt_occluded = _match_inventory_detail(
                    img,
                    bank,
                    layout.inventory_boxes,
                    cand,
                    memo=memo,
                    frame_size=frame_size,
                    crop_origin=crop_origin,
                )
                if alt:
                    owned, scores, missing_slots, slot_items, occluded_slots = (
                        alt,
                        alt_scores,
                        alt_missing,
                        alt_slots,
                        alt_occluded,
                    )
                    active_hud_scale = cand
                    if view_cache is not None:
                        view_cache.hud_scale = cand
                        view_cache.hud_scale_locked = True
                        inv_fp, _, _ = view_cache.lookup_owned(img, layout, frame_size=frame_size, crop_origin=crop_origin)
                    log.info("底部装备栏 HUD 缩放自校准：%.2f（命中 %d 件）", cand, len(alt))
                    break
        elif owned and view_cache is not None and not view_cache.hud_scale_locked:
            view_cache.hud_scale_locked = True
        conf = round(sum(scores) / len(scores), 3) if scores else 0.0
        inv_meta = {
            "scores": scores,
            "missing_slots": missing_slots,
            "slot_items": slot_items,
            "occluded_slots": occluded_slots,
            "confidence": conf,
        }
        if view_cache is not None and hud_scale is None:
            view_cache.store_owned(img, inv_fp, owned, inv_meta, frame_size=frame_size)
    else:
        scores = list((inv_meta or {}).get("scores") or ())
        missing_slots = list((inv_meta or {}).get("missing_slots") or list(range(len(owned), len(layout.inventory_boxes))))
        slot_items = dict((inv_meta or {}).get("slot_items") or {})
        occluded_slots = list((inv_meta or {}).get("occluded_slots") or ())
        conf = float((inv_meta or {}).get("confidence") or (1.0 if owned else 0.0))

    return {
        "items": owned,
        "scores": scores,
        "missing_slots": missing_slots,
        "slot_items": slot_items,
        "occluded_slots": occluded_slots,
        "confidence": conf,
        "hud_scale": round(active_hud_scale, 2),
        "timing_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def read_shop_inventory(
    img,
    bank: ItemIconBank,
    *,
    layout: ShopLayout = DEFAULT_LAYOUT,
    memo=None,
) -> dict:
    """识别商店左下侧常驻 6 格「已拥有」装备栏（独立于底部 HUD 缩放，无死亡灰化/冷却遮罩/快捷键数字干扰）。"""
    t0 = time.perf_counter()
    boxes = layout.shop_inventory_boxes
    if img is None or getattr(img, "size", 0) == 0 or not len(bank) or not boxes:
        return {
            "items": [],
            "scores": [],
            "missing_slots": list(range(len(boxes) or 6)),
            "slot_items": {},
            "slot_scores": {},
            "occluded_slots": [],
            "confidence": 0.0,
            "timing_ms": 0.0,
        }
    crops = [_crop(img, rel, anchor="center") for rel in boxes]
    if memo is not None:
        matches = [
            memo(("shop_left_inv", idx), c, lambda x: bank.classify(x, overlay_fallback=True), lambda m: m.sure)
            for idx, c in enumerate(crops)
        ]
    else:
        matches = [bank.classify(c, overlay_fallback=True) for c in crops]
    owned: list[str] = []
    scores: list[float] = []
    missing_slots: list[int] = []
    slot_items: dict[int, str] = {}
    slot_scores: dict[int, float] = {}
    occluded_slots: list[int] = []
    seen_owned: set[str] = set()
    for idx, (c, m) in enumerate(zip(crops, matches)):
        if m.sure and m.item_id is not None:
            sid = str(m.item_id)
            sc = round(float(m.score), 3)
            slot_items[idx] = sid
            slot_scores[idx] = sc
            if sid not in seen_owned:
                seen_owned.add(sid)
                owned.append(sid)
                scores.append(sc)
        else:
            missing_slots.append(idx)
            if not _flat(c):
                occluded_slots.append(idx)
    conf = round(sum(scores) / len(scores), 3) if scores else 0.0
    return {
        "items": owned,
        "scores": scores,
        "missing_slots": missing_slots,
        "slot_items": slot_items,
        "slot_scores": slot_scores,
        "occluded_slots": occluded_slots,
        "confidence": conf,
        "timing_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _fuse_open_shop_inventory(hud_inv: dict, shop_inv: dict) -> dict:
    """开店时融合「商店左下干净装备栏」与「底部 HUD 装备栏」：商店栏无冷却/死亡灰化优先采信，底部栏作补位兜底。"""
    shop_slots: dict[int, str] = dict(shop_inv.get("slot_items") or {})
    shop_scores: dict[int, float] = dict(shop_inv.get("slot_scores") or {})
    hud_slots: dict[int, str] = dict(hud_inv.get("slot_items") or {})
    hud_occ = set(hud_inv.get("occluded_slots") or ())
    shop_occ = set(shop_inv.get("occluded_slots") or ())
    shop_has_panel = bool(shop_slots)

    merged_slots: dict[int, str] = {}
    merged_items: list[str] = []
    merged_scores: list[float] = []
    missing_slots: list[int] = []
    occluded_slots: list[int] = []
    seen: set[str] = set()

    for idx in range(6):
        if idx in shop_slots:
            iid = shop_slots[idx]
            sc = float(shop_scores.get(idx, 0.95))
            merged_slots[idx] = iid
            if iid not in seen:
                seen.add(iid)
                merged_items.append(iid)
                merged_scores.append(round(sc, 3))
        elif idx in hud_slots:
            iid = hud_slots[idx]
            merged_slots[idx] = iid
            if iid not in seen:
                seen.add(iid)
                merged_items.append(iid)
                merged_scores.append(round(float(hud_inv.get("confidence") or 0.85), 3))
        else:
            missing_slots.append(idx)
            # 若商店左侧装备栏已确认存在且该格纯黑为空（不在 shop_occ 中），说明开店状态下该格确实为空/已售出；
            # 仅当商店栏该格非空遮挡，或商店栏不可用而底部 HUD 遮挡时才计入 occluded_slots。
            if (idx in shop_occ) or (not shop_has_panel and idx in hud_occ):
                occluded_slots.append(idx)

    conf = round(sum(merged_scores) / len(merged_scores), 3) if merged_scores else 0.0
    return {
        "items": merged_items,
        "scores": merged_scores,
        "missing_slots": missing_slots,
        "slot_items": merged_slots,
        "occluded_slots": occluded_slots,
        "confidence": conf,
        "source": "shop_inventory" if shop_has_panel else "hud_inventory",
        "hud_scale": hud_inv.get("hud_scale", 1.0),
        "timing_ms": round(float(hud_inv.get("timing_ms") or 0.0) + float(shop_inv.get("timing_ms") or 0.0), 2),
    }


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
    hud_scale: float | None = None,
    skip_scale_search: bool = False,
) -> dict:
    """截取游戏客户区 → {"open": bool, "quality": str, "slots": [...], "owned_items": [...], "timing_ms": {...}}。

    状态三分：
    - quality="closed"：顶栏门控/锚点未命中，商店确认关闭；
    - quality="degraded"：顶栏命中但当前帧格子不足，通过滞回器保留上一帧稳定装备格；超过容错窗口后才清空；
    - quality="ok"：正常识别。
    """
    t0 = time.perf_counter()
    if img is None or getattr(img, "size", 0) == 0 or not len(bank):
        return {"open": False, "quality": "closed", "slots": [], "owned_items": []}
    if not is_shop_open(img, anchor_reader, layout):
        # 若玩家把商店拖离了默认位置，尝试用金边动态定位后再校验一次顶栏
        dx_ref, dy_ref = detect_shop_offset(img) if layout is DEFAULT_LAYOUT else (0.0, 0.0)
        eff_layout = shift_layout(layout, dx_ref, dy_ref) if (dx_ref or dy_ref) else layout
        if eff_layout is layout or not is_shop_open(img, anchor_reader, eff_layout):
            if view_cache is not None:
                view_cache.clear_live()
            return {"open": False, "quality": "closed", "slots": [], "owned_items": []}
    else:
        dx_ref, dy_ref = detect_shop_offset(img) if layout is DEFAULT_LAYOUT else (0.0, 0.0)
        eff_layout = shift_layout(layout, dx_ref, dy_ref) if (dx_ref or dy_ref) else layout
    t_gate = time.perf_counter()

    h, w = img.shape[:2]

    def _scan_boxes(
        boxes: list[tuple[float, float, float, float]] | tuple[tuple[float, float, float, float], ...],
        prefix: str,
        *,
        anchor: str = "center",
    ) -> list[dict]:
        crops = [_crop(img, rel, anchor=anchor) for rel in boxes]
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
                    "box": _pixel_box(rel, w, h, origin, anchor=anchor),
                })
        return found

    view_fp = None
    slots: list[dict] | None = None
    shop_tab = "all"
    t_grid_ms = 0.0
    t_cls_ms = 0.0
    if view_cache is not None:
        view_fp, slots = view_cache.lookup_slots(img, origin, eff_layout)
    if slots is None:
        slots = []
        # 分流第 1 步：先用 3 张 80×80 大推荐卡极速判断（<0.5ms），命中 ≥2 张直接锁定「推荐」页跳过动态网格！
        if eff_layout.recommended_boxes:
            tc0 = time.perf_counter()
            big_slots = _scan_boxes(eff_layout.recommended_boxes, "shop_rec_big", anchor="center")
            t_cls_ms += (time.perf_counter() - tc0) * 1000.0
            if len(big_slots) >= 2:
                shop_tab = "recommended"
                pop_slots: list[dict] = []
                if eff_layout.popular_boxes:
                    tc1 = time.perf_counter()
                    pop_slots = _scan_boxes(eff_layout.popular_boxes, "shop_rec_pop", anchor="center")
                    t_cls_ms += (time.perf_counter() - tc1) * 1000.0
                slots = big_slots + pop_slots
        if shop_tab != "recommended":
            if eff_layout.grid_region is not None:
                tg0 = time.perf_counter()
                dyn_boxes = detect_shop_grid(img, eff_layout.grid_region)
                t_grid_ms = (time.perf_counter() - tg0) * 1000.0
                if dyn_boxes:
                    tc0 = time.perf_counter()
                    slots = _scan_boxes(dyn_boxes, "shop_dyn", anchor="raw")
                    t_cls_ms += (time.perf_counter() - tc0) * 1000.0
            if len(slots) < 2 and eff_layout.grid_boxes:
                tc0 = time.perf_counter()
                slots = _scan_boxes(eff_layout.grid_boxes, "shop_grid", anchor="center")
                t_cls_ms += (time.perf_counter() - tc0) * 1000.0
        if view_cache is not None and slots and (anchor_reader is not None or len(slots) >= min_slots_without_anchor):
            view_cache.store_slots(img, origin, view_fp, slots)
    else:
        # 命中缓存时也快速识别是否处于「推荐」页
        if eff_layout.recommended_boxes and any(((s["box"][2] - s["box"][0]) / max(0.25, ui_scale(w, h))) >= 60 for s in slots):
            shop_tab = "recommended"

    raw_count = len(slots)
    raw_degraded = (
        raw_count < min_slots_without_anchor
        if anchor_reader is None
        else raw_count < min(2, min_slots_without_anchor)
    )

    active_cat, active_cat_idx = (None, None) if shop_tab == "recommended" else detect_active_category(img, eff_layout)
    if view_cache is not None and (slots or view_cache.has_live_slots):
        # 格子数阈值判断前先过滞回器：单帧遮挡/低质量帧沿用上一帧稳定装备格与页签上下文，不闪烁
        slots = view_cache.stabilize_slots((w, h, origin, shop_tab, active_cat), slots, degraded=raw_degraded)
        if raw_degraded and view_cache.live_ctx is not None:
            shop_tab = view_cache.live_ctx[3]
            active_cat = view_cache.live_ctx[4]
            active_cat_idx = CATEGORY_INDEX.get(active_cat) if active_cat else None

    over_degraded_window = bool(
        raw_degraded and view_cache is not None and view_cache.degraded_streak > view_cache.hold_misses
    )
    if anchor_reader is None and (len(slots) < min_slots_without_anchor or over_degraded_window):
        if view_cache is not None:
            view_cache.clear_live()
        return {"open": False, "quality": "degraded", "slots": [], "owned_items": []}

    if anchor_reader is not None and over_degraded_window:
        if view_cache is not None:
            view_cache.clear_live()
        slots = []

    quality = "degraded" if raw_degraded else "ok"

    hud_inv = read_inventory(
        img,
        bank,
        layout=eff_layout,
        memo=memo,
        view_cache=view_cache,
        hud_scale=hud_scale,
        skip_scale_search=skip_scale_search,
    )
    shop_inv = read_shop_inventory(img, bank, layout=eff_layout, memo=memo)
    inv = _fuse_open_shop_inventory(hud_inv, shop_inv)
    owned = inv["items"]
    active_hud_scale = inv["hud_scale"]

    t_end = time.perf_counter()
    cat_px = (
        {
            code: _pixel_box(box, w, h, origin, anchor="center")
            for (code, _cn), box in zip(CATEGORY_TABS, eff_layout.category_boxes)
        }
        if eff_layout.category_boxes
        else {}
    )
    all_tab_px = (
        _pixel_box(eff_layout.all_items_tab_box, w, h, origin, anchor="center")
        if eff_layout.all_items_tab_box is not None
        else None
    )
    return {
        "open": True,
        "quality": quality,
        "stable": quality == "ok",
        "slots": slots,
        "owned_items": owned,
        "inventory_meta": {
            "scores": inv["scores"],
            "missing_slots": inv["missing_slots"],
            "slot_items": inv.get("slot_items") or {},
            "occluded_slots": inv.get("occluded_slots") or [],
            "confidence": inv["confidence"],
            "source": inv.get("source") or "hud_inventory",
        },
        "shop_tab": shop_tab,
        "active_category": active_cat,
        "active_category_idx": active_cat_idx,
        "category_boxes": cat_px,
        "all_items_tab_box": all_tab_px,
        "anchor_px": _pixel_box(eff_layout.anchor_box, w, h, origin, anchor="center"),
        "hud_scale": round(active_hud_scale, 2),
        "timing_ms": {
            "gate": round((t_gate - t0) * 1000.0, 2),
            "grid": round(t_grid_ms, 2),
            "classify": round(t_cls_ms, 2),
            "inv": inv["timing_ms"],
            "total": round((t_end - t0) * 1000.0, 2),
        },
    }
