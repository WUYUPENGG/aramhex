"""test.28 专项测试：小地图比例自动检测与持久化对齐 + 独立 25ms 关店看门狗 + 空背包跳过暴力缩放 + 低配省电模式。"""

from __future__ import annotations

import os

import cv2
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.vision import capture, minimap, shop, window


def _make_minimap_frame(w: int, h: int, ratio: float, margin_ratio: float = 0.012) -> np.ndarray:
    """合成带右下角正方形小地图金铜边框与内部纹理的游戏帧。"""
    rng = np.random.default_rng(42)
    frame = rng.integers(35, 75, size=(h, w, 3), dtype=np.uint8)
    m = max(4, int(round(h * margin_ratio)))
    side = int(round(h * ratio))
    x1, y1 = w - m, h - m
    x0, y0 = x1 - side, y1 - side
    # 小地图内部暗蓝地形 + 随机亮点/路径纹理
    inner = rng.integers(15, 110, size=(side, side, 3), dtype=np.uint8)
    frame[y0:y1, x0:x1] = inner
    # 锐利金属外框（3px 宽）
    border = (70, 165, 205)
    cv2.rectangle(frame, (x0, y0), (x1, y1), border, thickness=3)
    return frame


def test_minimap_ratio_detection_and_persistence(tmp_path):
    # 1) 检测 100% 默认比例 (~0.255) 与放大至 ~135% (~0.345) 的小地图
    f_default = _make_minimap_frame(1920, 1080, 0.255)
    r1 = minimap.detect_minimap_ratio(f_default)
    assert r1 is not None
    assert abs(r1 - 0.255) <= 0.015

    f_large = _make_minimap_frame(3840, 2160, 0.345)
    r2 = minimap.detect_minimap_ratio(f_large)
    assert r2 is not None
    assert abs(r2 - 0.345) <= 0.015

    # 纯黑加载帧绝不误检
    assert minimap.detect_minimap_ratio(np.zeros((1080, 1920, 3), np.uint8)) is None

    # 2) Engine 连续 2 帧一致后写入 settings.minimap_width_ratio 并持久化，后续一直沿用
    cfg_path = tmp_path / "config.json"
    s = Settings.load(cfg_path)
    assert s.minimap_width_ratio == 0.0
    eng = Engine(s, home=tmp_path)
    assert eng._observe_minimap_scale(f_large) is None  # 第 1 帧暂不落盘
    confirmed = eng._observe_minimap_scale(f_large)     # 第 2 帧确认并持久化
    assert confirmed is not None and abs(confirmed - 0.345) <= 0.015
    assert abs(eng.settings.minimap_width_ratio - confirmed) < 1e-6

    reloaded = Settings.load(cfg_path)
    assert abs(reloaded.minimap_width_ratio - confirmed) < 1e-6
    eng.stop()


def test_overlay_panel_width_tracks_minimap_ratio_and_dpr(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import overlay

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    s = Settings(check_data_updates=False)
    s._persist = False
    eng = Engine(s, home=tmp_path)
    panel = overlay.ControlPanel(eng)
    try:
        # 模拟 Windows 4K 150% DPI 缩放，默认 100% 小地图比例 -> 2160 * 0.255 / 1.5 = 367 逻辑像素（物理宽 551px = 小地图宽）
        monkeypatch.setattr(overlay.win, "IS_WINDOWS", True)
        monkeypatch.setattr(panel, "devicePixelRatioF", lambda: 1.5)
        panel._sync_resolution_scale(window.Rect(0, 0, 3840, 2160))
        assert panel._ui_width_px == round(round(2160 * minimap.DEFAULT_MINIMAP_RATIO) / 1.5)
        assert panel._target_phys_w == round(2160 * minimap.DEFAULT_MINIMAP_RATIO)
        assert panel._ui_font_px == 12  # 避免 150% DPI 下字号双重放大

        # 若检测到玩家小地图放大到 0.33（约 130%），浮窗立即同步加宽至对应小地图宽度
        eng.settings.minimap_width_ratio = 0.33
        panel._sync_resolution_scale(window.Rect(0, 0, 3840, 2160))
        assert panel._ui_width_px == round(round(2160 * 0.33) / 1.5)
        assert panel._target_phys_w == round(2160 * 0.33)
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
        eng.stop()


def test_shop_close_watchdog_clears_shop_independently(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    events: list[bool] = []
    eng.add_shop_listener(events.append)

    # 设置已开店状态及顶栏参考指纹
    header = np.full((46, 582, 3), (32, 22, 10), np.uint8)
    eng._shop_anchor_fp = shop.anchor_fingerprint(header)
    eng._set(shop={"open": True, "slots": [{"item_id": "2503"}], "anchor_px": (416, 80, 998, 126)})
    assert events == [True]

    # 模拟按 P 关店露出冷蓝冰面：独立看门狗单步立即清店并直推 False
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: np.full((rect.height, rect.width, 3), (138, 126, 114), np.uint8),
    )
    closed = eng._shop_close_watchdog_step(window.Rect(0, 0, 1920, 1080))
    assert closed is True
    assert eng.snapshot()["shop"] is None
    assert events == [True, False]
    eng.stop()


def test_empty_inventory_skips_five_scale_brute_force(monkeypatch):
    # 全暗均匀空槽画面下，read_inventory 只跑 1 次默认缩放匹配，不再暴力枚举 5 档缩放
    dark_frame = np.full((1080, 1920, 3), (14, 14, 16), np.uint8)
    calls = [0]

    class _FakeBank:
        def __len__(self):
            return 1

        def classify(self, crop, overlay_fallback=False):
            calls[0] += 1
            return type("M", (), {"sure": False, "item_id": None, "score": 0.0})()

    res = shop.read_inventory(dark_frame, _FakeBank())
    assert res["items"] == []
    assert calls[0] == 6  # 空槽时只扫默认 1 档 6 格，跳过其余 4 档（原本 30 次）


def test_low_power_mode_setting_and_speed_factor(tmp_path):
    cfg_path = tmp_path / "config.json"
    s = Settings.load(cfg_path)
    assert s.low_power_mode is False
    assert s.speed_factor == pytest.approx(1.0)
    s.set_by_user("low_power_mode", True)
    assert s.speed_factor == pytest.approx(2.0)
    assert s.save(cfg_path) is True
    reloaded = Settings.load(cfg_path)
    assert reloaded.low_power_mode is True
    assert reloaded.speed_factor == pytest.approx(2.0)
