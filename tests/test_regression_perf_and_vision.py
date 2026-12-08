"""自动化回归门禁（Gate 3 & Gate 5）：核心功能闭环、4K 视觉几何对齐、热路径延迟预算与合规红线静态审计。"""

from __future__ import annotations

import os
import pathlib
import re
import time

import cv2
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex import recommend
from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.vision import capture, minimap, shop, window
from lolhex.vision.detector import Offer


# ==================== 1. 命运之武器（3081）自动采集与首件联动端到端闭环 ====================


def test_weapon_of_destiny_auto_pick_and_first_item_priority(tmp_path, monkeypatch):
    """三选一点击命运之武器(3081)关屏后：自动记入 picked_augments，正序提权最高胜率首件传说装，买完首件后恢复常规路线。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng._set(phase="ingame")
    eng.set_hero("103")  # 阿狸

    hint = eng.store.augment_items("103", "3081")
    assert isinstance(hint, dict) and hint.get("items"), "阿狸在 hero_augment_items.json 应有命运之武器联动数据"
    expected_top1 = str(hint["items"][0].get("item") or hint["items"][0].get("item_id"))

    boxes = [(440, 420, 750, 470), (810, 420, 1120, 470), (1180, 420, 1490, 470)]
    # 模拟玩家鼠标移到第 0 张卡（3081 命运之武器）并点击选中，随后三选一关闭
    monkeypatch.setattr(window, "cursor_pos", lambda: (590, 520))
    eng._on_offer(Offer(["3081", "1029", "1373"], [], [], boxes))
    eng._on_offer(None)

    snap = eng.snapshot()
    assert "3081" in snap["picked_augments"]
    assert snap["last_offer_slots"] == ["3081", "1029", "1373"]

    # 未买成装前：命运之武器第 1 高胜率首件装必须正序排在首位且提权为 next_recommended_id
    rec_first = eng.shop_recommendations("103", owned_items=[])
    assert rec_first is not None
    syns = rec_first["augment_synergies"]
    assert syns and syns[0]["item_id"] == expected_top1
    assert syns[0]["badge_label"] == "命运武器"
    assert syns[0]["priority_override"] is True
    assert rec_first["next_recommended_id"] == expected_top1

    # 买完首件传说装备后：不再强行提权首件命运武器，回归正常后续出装
    rec_after = eng.shop_recommendations("103", owned_items=[expected_top1])
    assert rec_after is not None
    assert rec_after["next_recommended_id"] != expected_top1
    assert not any(s.get("priority_override") and s.get("rule_id") == "augment_stat_3081" for s in rec_after["augment_synergies"])

    # 浮窗快捷校正：点击 toggle_picked_augment 可取消/重新勾选
    eng.toggle_picked_augment("3081")
    assert "3081" not in eng.snapshot()["picked_augments"]
    eng.toggle_picked_augment("3081")
    assert "3081" in eng.snapshot()["picked_augments"]
    eng.stop()


# ==================== 2. 浮窗与右下角小地图左右双边像素级对齐 ====================


def test_overlay_right_and_left_edges_align_with_minimap_on_4k_dpi(tmp_path, monkeypatch):
    """4K @ 150% DPI 下：浮窗物理宽 = 小地图物理宽，且右边缘贴齐小地图右框（左右双边与小地图严格垂直对齐）。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import overlay

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    s = Settings(check_data_updates=False)
    s._persist = False
    s.minimap_width_ratio = 0.2569  # 实机 4K 校准值 (555px)
    eng = Engine(s, home=tmp_path)
    panel = overlay.ControlPanel(eng)
    placed_rects: dict[int, window.Rect] = {}
    try:
        game_rect = window.Rect(0, 0, 3840, 2160)
        monkeypatch.setattr(overlay.win, "IS_WINDOWS", True)
        monkeypatch.setattr(panel, "devicePixelRatioF", lambda: 1.5)
        monkeypatch.setattr(overlay.win, "add_companion", lambda hwnd: None)
        monkeypatch.setattr(overlay.win, "set_no_activate", lambda hwnd, on: None)
        icon_hwnd = int(panel.winId())
        body_hwnd = int(panel.body_win.winId())

        def fake_window_rect(hwnd):
            if hwnd in placed_rects:
                return placed_rects[hwnd]
            if hwnd == icon_hwnd:
                return window.Rect(3760, 135, 72, 72)
            return window.Rect(0, 0, 370, 200)

        def fake_set_window_rect(hwnd, r):
            placed_rects[hwnd] = r

        monkeypatch.setattr(overlay.win, "window_rect", fake_window_rect)
        monkeypatch.setattr(overlay.win, "set_window_rect", fake_set_window_rect)

        panel.expanded = True
        panel.show()
        panel.place(game_rect, in_client=False)

        assert body_hwnd in placed_rects
        body_r = placed_rects[body_hwnd]
        expected_w = round(2160 * 0.2569)  # 555px
        expected_margin = max(2, round(2160 * 0.002))  # 4px
        assert body_r.width == expected_w
        assert body_r.right == game_rect.right - expected_margin
        assert body_r.left == game_rect.right - expected_margin - expected_w
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
        eng.stop()


# ==================== 3. 热路径延迟与性能预算硬门槛（防未来更新偷偷变慢或引入拖影） ====================


def test_latency_budgets_for_shop_minimap_and_recommend(tmp_path, monkeypatch):
    """关键热路径稳态耗时预算回归测试（先预热一次消除磁盘/SIMD冷启动抖动，防止后续迭代引入拖影或卡顿）。"""
    # 3.1 商店顶栏门控 + 指纹比对稳态 < 15ms（4K 顶栏裁剪尺寸；实机 <0.5ms）
    header = np.full((92, 1164, 3), (32, 22, 10), np.uint8)
    fp = shop.anchor_fingerprint(header)
    shop.looks_like_shop_chrome_crop(header)
    shop.anchor_matches_fingerprint(header, fp)
    t0 = time.perf_counter()
    for _ in range(20):
        assert shop.looks_like_shop_chrome_crop(header) is True
        assert shop.anchor_matches_fingerprint(header, fp) is True
    avg_probe_ms = (time.perf_counter() - t0) * 1000.0 / 20.0
    assert avg_probe_ms < 15.0, f"顶栏探针过慢：{avg_probe_ms:.2f}ms（稳态预算 <15ms）"

    # 3.2 4K 小地图检测稳态 < 80ms（兼容 CI 双核虚拟机；本机实测 ~7ms）
    rng = np.random.default_rng(7)
    frame_4k = rng.integers(35, 75, size=(2160, 3840, 3), dtype=np.uint8)
    side = round(2160 * 0.255)
    x0, y0, x1, y1 = 3840 - 6 - side, 2160 - 6 - side, 3840 - 6, 2160 - 6
    frame_4k[y0:y1, x0:x1] = (28, 22, 16)
    cv2.line(frame_4k, (x0 + 30, y1 - 30), (x1 - 30, y0 + 30), (150, 140, 130), thickness=48)
    cv2.rectangle(frame_4k, (x0, y0), (x1, y1), (70, 165, 205), thickness=5)
    assert minimap.detect_minimap_ratio(frame_4k) is not None  # 预热 OpenCV SIMD
    t0 = time.perf_counter()
    for _ in range(3):
        ratio = minimap.detect_minimap_ratio(frame_4k)
        assert ratio is not None
    minimap_ms = (time.perf_counter() - t0) * 1000.0 / 3.0
    assert minimap_ms < 80.0, f"4K 小地图检测过慢：{minimap_ms:.2f}ms（稳态预算 <80ms）"

    # 3.3 独立关店看门狗单步到事件直推 < 30ms（实机 <1ms）
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    closed_at: list[float] = []
    eng.add_shop_listener(lambda is_open: (not is_open) and closed_at.append(time.perf_counter()))
    eng._shop_anchor_fp = fp
    eng._set(shop={"open": True, "slots": [{"item_id": "2503"}], "anchor_px": (832, 160, 1996, 252)})
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: np.full((rect.height, rect.width, 3), (138, 126, 114), np.uint8),
    )
    t_start = time.perf_counter()
    assert eng._shop_close_watchdog_step(window.Rect(0, 0, 3840, 2160)) is True
    assert closed_at, "关店未触发事件直推"
    close_ms = (closed_at[0] - t_start) * 1000.0
    assert close_ms < 30.0, f"关店看门狗延迟超标：{close_ms:.2f}ms（预算 <30ms）"

    # 3.4 商店推荐融合稳态 < 80ms & 海克斯三选一评分稳态 < 80ms（预热一次消除首次读盘抖动）
    assert eng.shop_recommendations("103", owned_items=[]) is not None
    t0 = time.perf_counter()
    rec = eng.shop_recommendations("103", owned_items=[])
    rec_ms = (time.perf_counter() - t0) * 1000.0
    assert rec is not None and rec_ms < 80.0, f"shop_recommendations 过慢：{rec_ms:.2f}ms"

    assert recommend.evaluate(eng.store, "103", ["3081", "1029", "1373"], rerolled_columns=[True, False, False]) is not None
    t0 = time.perf_counter()
    ev = recommend.evaluate(eng.store, "103", ["3081", "1029", "1373"], rerolled_columns=[True, False, False])
    ev_ms = (time.perf_counter() - t0) * 1000.0
    assert ev is not None and ev_ms < 80.0, f"recommend.evaluate 过慢：{ev_ms:.2f}ms"
    eng.stop()


# ==================== 4. 生产代码合规红线与敏感信息静态审计 ====================


def test_production_code_client_boundary_and_secrets_audit():
    """静态审计 lolhex/ 生产代码：严禁对 LCU/2999 发写请求，严禁遗留硬编码内网 IP 或个人用户名。"""
    root = pathlib.Path(__file__).resolve().parent.parent / "lolhex"
    private_ip_re = re.compile(r"\b192\.168\.\d+\.\d+\b")
    forbidden_write_re = re.compile(r"\b(requests|session)\.(post|put|delete|patch)\s*\(", re.I)

    for py in sorted(root.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        assert not private_ip_re.search(text), f"{py} 包含硬编码局域网 IP"
        assert "wuyupeng" not in text.lower(), f"{py} 包含个人用户名"
        if py.name in ("lcu_readonly.py", "live_client.py"):
            assert not forbidden_write_re.search(text), f"{py} 违反只读白名单红线：包含写请求方法"
