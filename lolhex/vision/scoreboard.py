"""模块 C2：局内 Tab / O 记分板识别（10 人头像 + 6 格出装 + 敌方 KDA，跨帧增量融合）。

坐标与性能设计：
- 严格按国服 4K（3840×2160）实机 `计分板.png` 校准到 1920×1080 基准，经 `shop.resolve_box(..., anchor="center")`
  自动适配 16:9（1080p/2K/4K）、16:10 笔记本、21:9/32:9 超宽屏；
- 顶栏外观门控 `<0.3ms`（兼容 SDR 深青蓝与 Windows HDR 泛灰冷色面板），平时未按 Tab 零开销；
- 10 个圆形英雄头像走 `IconBank` 向量点乘（~1ms），60 格装备走 `ItemIconBank.classify_batch()` 单次 BLAS 矩阵乘（~2ms）；
- `ScoreboardTracker` 跨多次按 Tab 增量保留已确认英雄/装备/KDA，战争迷雾 `?` 或短暂 OCR 失败绝不清空已有可信数据。
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import shop

log = logging.getLogger(__name__)

REF_W, REF_H = 1920, 1080
_KDA_RE = re.compile(r"(\d{1,2})\s*[/|\\]\s*(\d{1,2})\s*[/|\\]\s*(\d{1,2})")


def _r(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float, float, float]:
    return (x0 / REF_W, y0 / REF_H, x1 / REF_W, y1 / REF_H)


@dataclass(frozen=True)
class ScoreboardLayout:
    """Tab 记分板 1920×1080 基准归一化坐标（由实机 4K 计分板校准，左右对称偏移 +537px）。"""

    header_box: tuple[float, float, float, float]
    ally_portraits: tuple[tuple[float, float, float, float], ...]
    enemy_portraits: tuple[tuple[float, float, float, float], ...]
    ally_kda: tuple[tuple[float, float, float, float], ...]
    enemy_kda: tuple[tuple[float, float, float, float], ...]
    ally_items: tuple[tuple[tuple[float, float, float, float], ...], ...]
    enemy_items: tuple[tuple[tuple[float, float, float, float], ...], ...]
    left_score_box: tuple[float, float, float, float] = _r(895.0, 250.0, 950.0, 285.0)
    right_score_box: tuple[float, float, float, float] = _r(970.0, 250.0, 1025.0, 285.0)
    left_augments: tuple[tuple[tuple[float, float, float, float], ...], ...] = ()
    right_augments: tuple[tuple[tuple[float, float, float, float], ...], ...] = ()


def default_layout() -> ScoreboardLayout:
    """国服 4K 实机校准的 1920×1080 记分板布局（行距 76px，敌方列相对我方列严格 +537px）。"""
    header = _r(410, 240, 1510, 298)
    row_ys = (343.0, 419.0, 495.0, 571.0, 647.0)
    dx_enemy = 537.0
    p_half = 23.0  # 46×46 圆形英雄头像
    ally_p = tuple(_r(517.0 - p_half, yc - p_half, 517.0 + p_half, yc + p_half) for yc in row_ys)
    enemy_p = tuple(_r(517.0 + dx_enemy - p_half, yc - p_half, 517.0 + dx_enemy + p_half, yc + p_half) for yc in row_ys)

    ally_k = tuple(_r(615.0, yc - 16.0, 700.0, yc + 16.0) for yc in row_ys)
    enemy_k = tuple(_r(615.0 + dx_enemy, yc - 16.0, 700.0 + dx_enemy, yc + 16.0) for yc in row_ys)

    # 每行 6 格装备（34×34，步长 34px，垂直中心 yc + 8）
    i_half = 17.0
    ally_i = tuple(
        tuple(_r(732.0 + k * 34.0 - i_half, yc + 8.0 - i_half, 732.0 + k * 34.0 + i_half, yc + 8.0 + i_half) for k in range(6))
        for yc in row_ys
    )
    enemy_i = tuple(
        tuple(
            _r(732.0 + dx_enemy + k * 34.0 - i_half, yc + 8.0 - i_half, 732.0 + dx_enemy + k * 34.0 + i_half, yc + 8.0 + i_half)
            for k in range(6)
        )
        for yc in row_ys
    )
    # 每行左右外翼的 3×2 = 6 格已选海克斯图标（实机 4K 计分板精确测量校准到 1920×1080 基准）
    # 左侧第 0 行首格 x0=286.5, y0=318.0，列步长 28.8，行步长 32.5，格尺寸 27.0×28.5
    left_augs = []
    right_augs = []
    for row_idx in range(5):
        base_y = 318.0 + row_idx * 76.0
        l_row = []
        r_row = []
        for sub_r in range(2):
            y0 = base_y + sub_r * 32.5
            y1 = y0 + 28.5
            for col_c in range(3):
                lx0 = 286.5 + col_c * 28.8
                lx1 = lx0 + 27.0
                l_row.append(_r(lx0, y0, lx1, y1))
                # 右翼镜像排布（从左向右 3 列）
                rx0 = (REF_W - (286.5 + 2 * 28.8 + 27.0)) + col_c * 28.8
                rx1 = rx0 + 27.0
                r_row.append(_r(rx0, y0, rx1, y1))
        left_augs.append(tuple(l_row))
        right_augs.append(tuple(r_row))

    return ScoreboardLayout(
        header_box=header,
        ally_portraits=ally_p,
        enemy_portraits=enemy_p,
        ally_kda=ally_k,
        enemy_kda=enemy_k,
        ally_items=ally_i,
        enemy_items=enemy_i,
        left_augments=tuple(left_augs),
        right_augments=tuple(right_augs),
    )


DEFAULT_LAYOUT = default_layout()

_AUG_ICON_FILE = Path(__file__).resolve().parent.parent / "data" / "augment_icons.json"
_AUG_BANK_SINGLETON: "AugmentIconBank | None" = None


def _augment_feature(bgr) -> np.ndarray | None:
    """将海克斯图标（单色白/金/紫剪影）转为 26×26 居中零均值单位灰度向量，对稀有度染色不变。"""
    if bgr is None or getattr(bgr, "size", 0) == 0:
        return None
    if bgr.ndim == 3 and bgr.shape[2] == 4:
        alpha = bgr[:, :, 3:4].astype(np.float32) / 255.0
        bg = np.array([28.0, 18.0, 10.0], dtype=np.float32)
        comp = (bgr[:, :, :3].astype(np.float32) * alpha + bg * (1.0 - alpha)).astype(np.uint8)
        gray = cv2.cvtColor(comp, cv2.COLOR_BGR2GRAY)
    elif bgr.ndim == 3:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        gray = bgr
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    center = small[3:29, 3:29]
    center = center - float(center.mean())
    norm = float(np.linalg.norm(center))
    if norm < 1e-5:
        return None
    return (center / norm).ravel()


class AugmentIconBank:
    """离线海克斯图标向量库（lolhex/data/augment_icons.json），用于 Tab 记分板 3×2 已选海克斯双重巩固校验。"""

    def __init__(self, vectors: dict[str, np.ndarray]):
        self._ids: list[str] = list(vectors.keys())
        self._id_to_idx: dict[str, int] = {aid: i for i, aid in enumerate(self._ids)}
        self._mat: np.ndarray = (
            np.stack([vectors[aid] for aid in self._ids], axis=0).astype(np.float32)
            if self._ids
            else np.zeros((0, 26 * 26), dtype=np.float32)
        )

    def __len__(self) -> int:
        return len(self._ids)

    @classmethod
    def load_bundled(cls, path: Path = _AUG_ICON_FILE) -> "AugmentIconBank":
        global _AUG_BANK_SINGLETON
        if path == _AUG_ICON_FILE and _AUG_BANK_SINGLETON is not None:
            return _AUG_BANK_SINGLETON
        vectors: dict[str, np.ndarray] = {}
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            icons = raw.get("icons") if isinstance(raw, dict) and isinstance(raw.get("icons"), dict) else raw
            if isinstance(icons, dict):
                for aid, b64 in icons.items():
                    if not isinstance(b64, str) or not b64:
                        continue
                    arr = np.frombuffer(base64.b64decode(b64), np.uint8)
                    ic = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
                    fv = _augment_feature(ic)
                    if fv is not None:
                        vectors[str(aid)] = fv
        except Exception as e:
            log.debug("加载离线海克斯图标库失败：%s", e)
        bank = cls(vectors)
        if path == _AUG_ICON_FILE:
            _AUG_BANK_SINGLETON = bank
        return bank

    @staticmethod
    def is_empty_slot(crop) -> bool:
        if crop is None or getattr(crop, "size", 0) == 0 or min(crop.shape[:2]) < 8:
            return True
        # 裁掉 2px 边框后检测是否为暗黑空格子（实测空格 std≈7.8, max≈22；有图标 std≈50–60）
        inner = crop[2:-2, 2:-2] if min(crop.shape[:2]) >= 12 else crop
        gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY) if inner.ndim == 3 else inner
        return float(gray.std()) < 16.0 or int(gray.max()) < 42

    def classify_slot(
        self,
        crop,
        *,
        candidates: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> tuple[str | None, float, str]:
        """识别单个记分板海克斯图标槽位；优先在本局出现过的候选池内精匹配，杜绝同图族歧义。"""
        if not len(self) or self.is_empty_slot(crop):
            return None, 0.0, "empty"
        inner = crop[2:-2, 2:-2] if min(crop.shape[:2]) >= 12 else crop
        fv = _augment_feature(inner)
        if fv is None:
            return None, 0.0, "empty"

        # 1. 优先在本局真实出现过的候选海克斯里比对（如 3 选 1 候选池内图标差异极大，近乎 100% 精准）
        if candidates:
            cand_idxs = [self._id_to_idx[str(c)] for c in candidates if str(c) in self._id_to_idx]
            if cand_idxs:
                c_scores = self._mat[cand_idxs] @ fv
                order = np.argsort(-c_scores)
                best_i = int(order[0])
                best_sc = float(c_scores[best_i])
                second_sc = float(c_scores[int(order[1])]) if len(order) > 1 else -1.0
                if best_sc >= 0.52 and (len(order) == 1 or (best_sc - second_sc) >= 0.04 or best_sc >= 0.68):
                    return self._ids[cand_idxs[best_i]], round(best_sc, 3), "candidate"

        # 2. 兜底全库 246 枚图标匹配（适合中途启动助手、未见过三选一历史）
        scores = self._mat @ fv
        order = np.argsort(-scores)
        best_i = int(order[0])
        best_sc = float(scores[best_i])
        second_sc = float(scores[int(order[1])]) if len(order) > 1 else -1.0
        if best_sc >= 0.72 and (best_sc - second_sc) >= 0.035:
            return self._ids[best_i], round(best_sc, 3), "full_bank"
        return None, round(best_sc, 3), "uncertain"


def read_my_augments(
    img,
    *,
    ally_side: str,
    my_row_idx: int,
    aug_bank: AugmentIconBank | None = None,
    offer_history: list[dict] | None = None,
    layout: ScoreboardLayout = DEFAULT_LAYOUT,
) -> list[dict]:
    """扫描 Tab 记分板上玩家所在行的 3×2 已选海克斯图标，用于选后双重巩固校验。"""
    if img is None or getattr(img, "size", 0) == 0:
        return []
    aug_rows = layout.right_augments if ally_side == "right" else layout.left_augments
    if not (0 <= my_row_idx < len(aug_rows)):
        return []
    bank = aug_bank if aug_bank is not None else AugmentIconBank.load_bundled()
    if not len(bank):
        return []

    history = [h for h in (offer_history or ()) if isinstance(h, dict)]
    all_candidates: list[str] = []
    for h in history:
        for cid in (h.get("candidates") or ()):
            scid = str(cid)
            if scid and scid not in all_candidates:
                all_candidates.append(scid)

    results: list[dict] = []
    seen_ids: set[str] = set()
    for slot_idx, box in enumerate(aug_rows[my_row_idx]):
        crop = _crop(img, box)
        if bank.is_empty_slot(crop):
            continue
        # 第 k 格优先对应该局第 k 轮三选一的候选池；若未命中再放宽到本局全部见过的候选池
        round_cands = [str(c) for c in (history[slot_idx].get("candidates") or ()) if c] if slot_idx < len(history) else []
        aid, score, via = (None, 0.0, "empty")
        if round_cands:
            aid, score, via = bank.classify_slot(crop, candidates=round_cands)
            if aid:
                via = "round_candidate"
        if not aid and all_candidates:
            rem_cands = [c for c in all_candidates if c not in seen_ids]
            aid, score, via = bank.classify_slot(crop, candidates=rem_cands or all_candidates)
            if aid:
                via = "match_candidate"
        if not aid:
            aid, score, via = bank.classify_slot(crop, candidates=None)
        if aid and aid not in seen_ids:
            seen_ids.add(aid)
            results.append({"slot": slot_idx, "augment_id": aid, "score": score, "via": via})
    return results


def _crop(img, box: tuple[float, float, float, float]):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = shop.resolve_box(box, w, h, anchor="center")
    return img[y0:y1, x0:x1]


def looks_like_scoreboard_chrome_crop(crop) -> bool:
    """<0.3ms 记分板顶栏外观初筛（兼容 SDR 深青蓝与 Windows HDR 泛白帧）。"""
    if crop is None or getattr(crop, "size", 0) == 0:
        return False
    small = cv2.resize(crop, (64, 12), interpolation=cv2.INTER_AREA)
    med = np.median(small.reshape(-1, 3), axis=0)
    b, g, r = float(med[0]), float(med[1]), float(med[2])
    lum_max = max(b, g, r)
    # 实机记分板顶栏中位 BGR 约 (43, 33, 14)，明显偏青蓝且非常均匀
    sample = crop[::2, ::2] if min(crop.shape[:2]) >= 16 else crop
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY).astype(np.float32)
    g_med = float(np.median(gray))
    mad = float(np.median(np.abs(gray - g_med)))
    if lum_max <= 95.0 and b + 6.0 >= r and mad <= 18.0:
        return True
    if 95.0 < lum_max <= 165.0 and b + 4.0 >= r and abs(b - g) <= 28.0:
        return float(gray.std()) <= 40.0 and mad <= 16.0
    return False


def is_scoreboard_open(img, layout: ScoreboardLayout = DEFAULT_LAYOUT) -> bool:
    if img is None or getattr(img, "size", 0) == 0:
        return False
    return looks_like_scoreboard_chrome_crop(_crop(img, layout.header_box))


def parse_kda(text: str | None) -> tuple[int, int, int] | None:
    """解析单行 KDA 文本（如 '12/3/8'），容忍空格与常见 O/0、l/1 误读。"""
    if not text:
        return None
    cleaned = str(text).strip().translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "｜": "|"}))
    m = _KDA_RE.search(cleaned)
    if not m:
        return None
    k, d, a = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if k > 99 or d > 99 or a > 99:
        return None
    return (k, d, a)


def compute_threat_score(kills: int, deaths: int, assists: int, n_items: int = 0) -> tuple[float, bool]:
    """根据 KDA 与成装数评估单个敌方单位的发育威胁分与是否「发育领先/杀穿」。"""
    kda_ratio = (kills + assists * 0.5) / max(1, deaths)
    kill_lead = kills - deaths
    score = round(kills * 1.2 + assists * 0.35 - deaths * 0.8 + n_items * 0.4, 2)
    fed = (kills >= 6 and kill_lead >= 3) or (kills >= 5 and kda_ratio >= 4.0) or (kills >= 9 and kill_lead >= 1)
    return score, fed


def detect_scoreboard_ally_side(
    img,
    left_rows: list[dict],
    right_rows: list[dict],
    *,
    my_hero_id: str | None = None,
    known_ally_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    layout: ScoreboardLayout = DEFAULT_LAYOUT,
) -> str:
    """自动判定 Tab 记分板哪一列是我方（'left' 或 'right'）。

    三重信号优先级：
    1. 己方英雄 ID（my_hero_id）独占落在哪一列；
    2. 选人/加载阶段已知我方阵容（known_ally_ids）与左右列重合度；
    3. 记分板顶栏左右比分数字颜色（相对队伍色下，蓝色为我方、红色为敌方）。
    """
    left_ids = {str(r["hero_id"]) for r in left_rows if r.get("hero_id")}
    right_ids = {str(r["hero_id"]) for r in right_rows if r.get("hero_id")}

    if my_hero_id:
        sm = str(my_hero_id)
        in_left = sm in left_ids
        in_right = sm in right_ids
        if in_right and not in_left:
            return "right"
        if in_left and not in_right:
            return "left"

    if known_ally_ids:
        known = {str(x) for x in known_ally_ids if x}
        if known:
            l_hit = len(left_ids & known)
            r_hit = len(right_ids & known)
            if r_hit > l_hit and r_hit >= 2:
                return "right"
            if l_hit > r_hit and l_hit >= 2:
                return "left"

    if img is not None and getattr(img, "size", 0) > 0:
        lc = _crop(img, layout.left_score_box)
        rc = _crop(img, layout.right_score_box)
        if lc is not None and lc.size > 0 and rc is not None and rc.size > 0:
            def _rb_counts(crop):
                b = crop[:, :, 0].astype(np.int16)
                r = crop[:, :, 2].astype(np.int16)
                red_px = int(((r > 130) & ((r - b) > 55)).sum())
                blue_px = int(((b > 130) & ((b - r) > 40)).sum())
                return red_px, blue_px

            l_red, l_blue = _rb_counts(lc)
            r_red, r_blue = _rb_counts(rc)
            if l_red >= 20 and r_blue >= 20 and l_red > l_blue * 2 and r_blue > r_red * 2:
                return "right"
            if l_blue >= 20 and r_red >= 20 and l_blue > l_red * 2 and r_red > r_blue * 2:
                return "left"

    return "left"


def read_scoreboard(
    img,
    hero_bank,
    item_bank=None,
    *,
    kda_reader=None,
    layout: ScoreboardLayout = DEFAULT_LAYOUT,
    skip_chrome_gate: bool = False,
    min_heroes: int = 3,
    my_hero_id: str | None = None,
    known_ally_ids: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict:
    """从游戏截图读取 Tab 记分板：双方 5 人头像、装备格与敌方 KDA。"""
    if img is None or getattr(img, "size", 0) == 0:
        return {"open": False, "allies": [], "enemies": []}
    if not skip_chrome_gate and not is_scoreboard_open(img, layout):
        return {"open": False, "allies": [], "enemies": []}

    def _scan_side(portrait_boxes, item_rows, kda_boxes, *, read_kda: bool) -> list[dict]:
        rows: list[dict] = []
        # 批量一次识别 5×6=30 个装备格（~1.5ms）
        flat_crops = [_crop(img, b) for row in item_rows for b in row]
        flat_matches = item_bank.classify_batch(flat_crops) if (item_bank is not None and len(item_bank)) else [None] * len(flat_crops)
        for idx in range(5):
            hid = None
            h_score = 0.0
            if hero_bank is not None and idx < len(portrait_boxes):
                m = hero_bank.classify(_crop(img, portrait_boxes[idx]))
                if m.sure:
                    hid = str(m.hero_id)
                    h_score = round(float(m.score), 3)
            items: list[str] = []
            seen_it: set[str] = set()
            row_matches = flat_matches[idx * 6 : (idx + 1) * 6]
            for im in row_matches:
                if im is not None and im.sure and im.item_id not in seen_it:
                    seen_it.add(im.item_id)
                    items.append(str(im.item_id))
            kda_tuple = None
            if read_kda and kda_reader is not None and idx < len(kda_boxes):
                try:
                    raw_kda = kda_reader(_crop(img, kda_boxes[idx]))
                    txt = raw_kda[0] if isinstance(raw_kda, tuple) else raw_kda
                    kda_tuple = parse_kda(txt)
                except Exception:
                    kda_tuple = None
            threat = 0.0
            fed = False
            if kda_tuple is not None:
                threat, fed = compute_threat_score(kda_tuple[0], kda_tuple[1], kda_tuple[2], len(items))
            rows.append({
                "slot": idx,
                "hero_id": hid,
                "hero_score": h_score,
                "items": items,
                "kda": list(kda_tuple) if kda_tuple is not None else None,
                "kills": kda_tuple[0] if kda_tuple is not None else None,
                "deaths": kda_tuple[1] if kda_tuple is not None else None,
                "assists": kda_tuple[2] if kda_tuple is not None else None,
                "threat_score": threat,
                "fed": fed,
            })
        return rows

    # 先扫右列再扫左列：双方都读取 KDA 与实时装备，保持已有测试按右列顺序消费 kda_reader 的兼容契约；
    # 再根据己方英雄 / 已知队友 / 顶栏红蓝比分色自动判定左右敌我归属，杜绝红蓝方判反。
    right_rows = _scan_side(layout.enemy_portraits, layout.enemy_items, layout.enemy_kda, read_kda=True)
    left_rows = _scan_side(layout.ally_portraits, layout.ally_items, layout.ally_kda, read_kda=True)
    ally_side = detect_scoreboard_ally_side(
        img,
        left_rows,
        right_rows,
        my_hero_id=my_hero_id,
        known_ally_ids=known_ally_ids,
        layout=layout,
    )
    if ally_side == "right":
        allies, enemies = right_rows, left_rows
    else:
        allies, enemies = left_rows, right_rows
    recognized_heroes = sum(1 for r in (*allies, *enemies) if r["hero_id"])
    recognized_kdas = sum(1 for r in (*allies, *enemies) if r["kda"] is not None)
    if recognized_heroes < min_heroes and recognized_kdas < 3:
        return {"open": False, "allies": [], "enemies": []}
    return {
        "open": True,
        "ally_side": ally_side,
        "allies": allies,
        "enemies": enemies,
        "enemy_ids": [r["hero_id"] for r in enemies if r["hero_id"]],
        "ally_ids": [r["hero_id"] for r in allies if r["hero_id"]],
    }


class ScoreboardTracker:
    """跨帧增量合并 Tab 记分板结果：迷雾 `?` 或单帧 OCR 失败绝不覆盖已确认数据；
    同一槽位头像身份变化时先暂存新身份及对应装备/KDA，连续确认后再切换，绝不把新装备/KDA 错配到旧英雄上。"""

    def __init__(self, identity_confirm_frames: int = 2):
        self.identity_confirm_frames = max(1, int(identity_confirm_frames))
        self._allies: dict[int, dict] = {}
        self._enemies: dict[int, dict] = {}
        self._ally_side: str | None = None
        self._frames = 0

    def reset(self) -> None:
        self._allies.clear()
        self._enemies.clear()
        self._ally_side = None
        self._frames = 0

    def _init_row(self, row: dict) -> dict:
        kda = list(row["kda"]) if row.get("kda") is not None else None
        items = list(row.get("items") or ())
        hid = row.get("hero_id")
        return {
            **row,
            "items": items,
            "kda": kda,
            "identity_confirmed": bool(hid),
            "items_confirmed": bool(items),
            "kda_confirmed": kda is not None,
            "pending_identity": None,
        }

    def _apply_stats(self, target: dict, items: list[str] | None, kda: list[int] | None, *, replace: bool = False) -> None:
        if replace:
            target["items"] = list(items or ())
            target["items_confirmed"] = bool(target["items"])
            if kda is not None:
                k, d, a = kda
                target["kda"] = [k, d, a]
                target["kills"], target["deaths"], target["assists"] = k, d, a
                threat, fed = compute_threat_score(k, d, a, len(target["items"]))
                target["threat_score"] = threat
                target["fed"] = fed
                target["kda_confirmed"] = True
            else:
                target["kda"] = None
                target["kills"] = target["deaths"] = target["assists"] = None
                target["threat_score"] = 0.0
                target["fed"] = False
                target["kda_confirmed"] = False
            return

        if items:
            target["items"] = list(items)
            target["items_confirmed"] = True
        if kda is not None:
            k, d, a = kda
            target["kda"] = [k, d, a]
            target["kills"], target["deaths"], target["assists"] = k, d, a
            threat, fed = compute_threat_score(k, d, a, len(target.get("items") or ()))
            target["threat_score"] = threat
            target["fed"] = fed
            target["kda_confirmed"] = True

    def _merge_row(self, bucket: dict[int, dict], row: dict) -> None:
        slot = int(row.get("slot", 0))
        prev = bucket.get(slot)
        if prev is None:
            bucket[slot] = self._init_row(row)
            return

        merged = dict(prev)
        prev_hid = prev.get("hero_id")
        prev_score = float(prev.get("hero_score") or 0.0)
        row_hid = row.get("hero_id")
        row_score = float(row.get("hero_score") or 0.0)
        row_items = list(row.get("items") or ())
        row_kda = list(row["kda"]) if row.get("kda") is not None else None

        # 情况 1：本帧迷雾缺头像，或同英雄，或旧槽位尚无英雄（首次现身）
        if not row_hid or not prev_hid or row_hid == prev_hid:
            if row_hid and (not prev_hid or row_score >= prev_score):
                merged["hero_id"] = row_hid
                merged["hero_score"] = row_score
                merged["identity_confirmed"] = True
            if row_hid == prev_hid:
                merged["pending_identity"] = None
            self._apply_stats(merged, row_items, row_kda, replace=False)
            bucket[slot] = merged
            return

        # 情况 2：槽位出现不同英雄 ID —— 绝不把本帧装备和 KDA 直接合并到旧英雄上
        if row_score <= prev_score:
            # 置信度未超过已确认头像：保持旧英雄与旧装备/KDA 不变，仅忽略低分冲突帧
            bucket[slot] = merged
            return

        pending = prev.get("pending_identity")
        if isinstance(pending, dict) and pending.get("hero_id") == row_hid:
            frames = int(pending.get("frames") or 1) + 1
            best_score = max(float(pending.get("hero_score") or 0.0), row_score)
            cand_items = row_items or list(pending.get("items") or ())
            cand_kda = row_kda if row_kda is not None else pending.get("kda")
        else:
            frames = 1
            best_score = row_score
            cand_items = row_items
            cand_kda = row_kda

        if frames >= self.identity_confirm_frames:
            # 连续确认新身份：整体切换身份，并用新身份专属的装备/KDA 替换（绝不混入旧英雄数据）
            merged["hero_id"] = row_hid
            merged["hero_score"] = best_score
            merged["identity_confirmed"] = True
            merged["pending_identity"] = None
            self._apply_stats(merged, cand_items, cand_kda, replace=True)
        else:
            # 尚未确认：旧英雄及其已确认装备/KDA 保持不变，新身份数据暂存在 pending_identity
            merged["pending_identity"] = {
                "hero_id": row_hid,
                "hero_score": best_score,
                "items": cand_items,
                "kda": list(cand_kda) if cand_kda is not None else None,
                "frames": frames,
            }
        bucket[slot] = merged

    def observe(self, raw: dict) -> dict | None:
        if not isinstance(raw, dict) or not raw.get("open"):
            return None
        raw_side = raw.get("ally_side")
        if raw_side in ("left", "right"):
            if self._ally_side is not None and raw_side != self._ally_side:
                # 敌我左右归属发生纠正：先互换历史桶再合并，避免旧敌方污染新我方
                self._allies, self._enemies = self._enemies, self._allies
            self._ally_side = raw_side
        self._frames += 1
        for r in raw.get("allies") or ():
            self._merge_row(self._allies, r)
        for r in raw.get("enemies") or ():
            self._merge_row(self._enemies, r)
        return self.snapshot()

    def snapshot(self) -> dict | None:
        if self._frames == 0:
            return None
        allies = [dict(self._allies[i]) for i in sorted(self._allies)]
        enemies = [dict(self._enemies[i]) for i in sorted(self._enemies)]
        enemy_ids: list[str] = []
        seen: set[str] = set()
        for r in enemies:
            hid = r.get("hero_id")
            if hid and hid not in seen:
                seen.add(hid)
                enemy_ids.append(str(hid))
        ally_ids = [str(r["hero_id"]) for r in allies if r.get("hero_id")]
        return {
            "source": "scoreboard_ocr",
            "frames": self._frames,
            "allies": allies,
            "enemies": enemies,
            "enemy_ids": enemy_ids,
            "ally_ids": ally_ids,
        }
