"""游戏右下角小地图边框宽度自动检测（纯 OpenCV，<1ms）。

默认按 LOL 标准 100% 小地图比例（窗口高度的 25.5%，1080p≈275px / 4K≈551px）对齐浮窗；
进入对局后首次识别右下角小地图金属边框实际物理宽度，连续两帧一致后持久化到 config.json，
之后一直沿用该比例，不再重复扫描。
"""

from __future__ import annotations

import cv2
import numpy as np

# LOL 16:9 标准 100% 小地图外框宽度 / 游戏窗口高度（1080p 约 275px，2K 约 367px，4K 约 551px）
DEFAULT_MINIMAP_RATIO: float = 0.255
MIN_MINIMAP_RATIO: float = 0.18
MAX_MINIMAP_RATIO: float = 0.45
_ROI_FRAC: float = 0.46
_ROI_DIM: int = 240


def detect_minimap_ratio(img: np.ndarray | None) -> float | None:
    """从完整游戏画面右下角检测正方形小地图外框，返回 `minimap_width / frame_height`；未命中返回 None。"""
    if img is None or getattr(img, "size", 0) == 0:
        return None
    h, w = img.shape[:2]
    if h < 400 or w < 640:
        return None
    roi_px = min(h, w, max(64, int(round(h * _ROI_FRAC))))
    crop = img[h - roi_px : h, w - roi_px : w]
    if crop.size == 0:
        return None

    small = cv2.resize(crop, (_ROI_DIM, _ROI_DIM), interpolation=cv2.INTER_AREA)
    gray_raw = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    # 排除加载黑屏或纯色异常帧
    if float(gray_raw.std()) < 10.0:
        return None
    # 轻微高斯平滑抑制作战地面高频噪点，同时保留小地图直线金属外框
    gray = cv2.GaussianBlur(gray_raw, (3, 3), 0.0)

    # 计算水平/垂直边缘强度（小地图顶部横边强 Gy，左侧竖边强 Gx）
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))

    # 3px 带宽最大值池化，容忍缩放抗锯齿 1px 偏移
    gy_band = np.maximum(gy, np.maximum(np.roll(gy, 1, axis=0), np.roll(gy, -1, axis=0)))
    gx_band = np.maximum(gx, np.maximum(np.roll(gx, 1, axis=1), np.roll(gx, -1, axis=1)))

    edge_thr = max(24.0, float(np.percentile(np.maximum(gx, gy), 68)))
    gy_hit = (gy_band >= edge_thr).astype(np.float32)
    gx_hit = (gx_band >= edge_thr).astype(np.float32)

    # 前缀和加速，搜索耗时 <0.4ms
    gy_cs = np.pad(gy_hit.cumsum(axis=1), ((0, 0), (1, 0)))
    gx_cs = np.pad(gx_hit.cumsum(axis=0), ((1, 0), (0, 0)))
    gy_str_cs = np.pad(np.minimum(gy_band, 255.0).cumsum(axis=1), ((0, 0), (1, 0)))
    gx_str_cs = np.pad(np.minimum(gx_band, 255.0).cumsum(axis=0), ((1, 0), (0, 0)))
    # 小地图最外圈是金属古铜/金色边框（R - B >= 12），加轻微偏好避免误锁到内圈地图边界
    b_ch = small[:, :, 0].astype(np.int16)
    g_ch = small[:, :, 1].astype(np.int16)
    r_ch = small[:, :, 2].astype(np.int16)
    gold = ((r_ch > 55) & (g_ch > 45) & ((r_ch - b_ch) >= 12)).astype(np.float32)
    gold_h = np.maximum(gold, np.maximum(np.roll(gold, 1, axis=0), np.roll(gold, -1, axis=0)))
    gold_v = np.maximum(gold, np.maximum(np.roll(gold, 1, axis=1), np.roll(gold, -1, axis=1)))
    gold_h_cs = np.pad(gold_h.cumsum(axis=1), ((0, 0), (1, 0)))
    gold_v_cs = np.pad(gold_v.cumsum(axis=0), ((1, 0), (0, 0)))

    s_min = max(40, int(round(_ROI_DIM * (MIN_MINIMAP_RATIO / _ROI_FRAC))))
    s_max = min(_ROI_DIM - 4, int(round(_ROI_DIM * (MAX_MINIMAP_RATIO / _ROI_FRAC))))
    m_max = max(2, int(round(_ROI_DIM * (0.025 / _ROI_FRAC))))

    best_score = 0.0
    best_s = 0
    for m in range(0, m_max + 1, 2):
        x1 = _ROI_DIM - m
        y1 = _ROI_DIM - m
        max_s_here = min(s_max, x1 - 2, y1 - 2)
        for s in range(s_min, max_s_here + 1, 2):
            x0 = x1 - s
            y0 = y1 - s
            top_cov = float(gy_cs[y0, x1] - gy_cs[y0, x0]) / s
            if top_cov < 0.58:
                continue
            left_cov = float(gx_cs[y1, x0] - gx_cs[y0, x0]) / s
            if left_cov < 0.58:
                continue
            top_str = float(gy_str_cs[y0, x1] - gy_str_cs[y0, x0]) / (s * 255.0)
            left_str = float(gx_str_cs[y1, x0] - gx_str_cs[y0, x0]) / (s * 255.0)
            top_gold = float(gold_h_cs[y0, x1] - gold_h_cs[y0, x0]) / s
            left_gold = float(gold_v_cs[y1, x0] - gold_v_cs[y0, x0]) / s
            score = (
                min(top_cov, left_cov) * 0.55
                + min(top_str, left_str) * 0.25
                + min(top_gold, left_gold) * 0.20
                - (m / float(_ROI_DIM)) * 0.35
            )
            if score > best_score:
                best_score = score
                best_s = s

    if best_score < 0.42 or best_s <= 0:
        return None

    # 校验小地图内部有真实地图纹理而非纯色/黑屏块（嚎哭深渊暗色底图标准差通常 ≥ 6）
    m_check = max(4, int(round(_ROI_DIM * 0.015 / _ROI_FRAC)))
    inner = gray_raw[max(0, _ROI_DIM - best_s + 4) : _ROI_DIM - m_check, max(0, _ROI_DIM - best_s + 4) : _ROI_DIM - m_check]
    if inner.size == 0 or float(inner.std()) < 4.0:
        return None

    ratio = (best_s / float(_ROI_DIM)) * (roi_px / float(h))
    if not (MIN_MINIMAP_RATIO <= ratio <= MAX_MINIMAP_RATIO):
        return None
    return round(float(ratio), 4)


class MinimapScaleTracker:
    """首次入局连续 2 帧一致确认小地图缩放比例，确认后锁定并持久化。"""

    def __init__(self, required_hits: int = 2, tol: float = 0.018):
        self.required_hits = max(1, int(required_hits))
        self.tol = float(tol)
        self._samples: list[float] = []
        self.confirmed_ratio: float | None = None

    @property
    def done(self) -> bool:
        return self.confirmed_ratio is not None

    def reset(self) -> None:
        self._samples.clear()
        self.confirmed_ratio = None

    def observe(self, img: np.ndarray | None) -> float | None:
        if self.done:
            return self.confirmed_ratio
        r = detect_minimap_ratio(img)
        if r is None:
            return None
        if self._samples and abs(r - self._samples[-1]) > self.tol:
            self._samples = [r]
            return None
        self._samples.append(r)
        if len(self._samples) >= self.required_hits:
            self.confirmed_ratio = round(float(np.median(self._samples)), 4)
            return self.confirmed_ratio
        return None
