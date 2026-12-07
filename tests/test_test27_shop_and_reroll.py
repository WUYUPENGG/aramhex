"""test.27 专项测试：商店快关慢扫防残影 + 海克斯已重随卡位追踪与跨卡重随建议。"""

from __future__ import annotations

import base64
import os

import cv2
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex import recommend
from lolhex.config import Settings
from lolhex.data.icons import bundled_icons
from lolhex.engine import Engine
from lolhex.vision import capture, shop, window
from lolhex.vision.detector import Offer


def _decode_item(iid: str) -> np.ndarray:
    raw_items = bundled_icons().get("item") or {}
    img = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return img


def _make_shop_frame(slot_ids: list[str], *, w: int = 1920, h: int = 1080) -> np.ndarray:
    frame = np.full((h, w, 3), (180, 180, 180), np.uint8)
    ax0, ay0, ax1, ay1 = shop.resolve_box(shop.DEFAULT_LAYOUT.anchor_box, w, h, anchor="center")
    frame[ay0:ay1, ax0:ax1] = (32, 22, 10)
    gx0, gy0, gx1, gy1 = shop.resolve_box(shop.DEFAULT_LAYOUT.grid_region, w, h, anchor="center")
    frame[gy0:gy1, gx0:gx1] = (20, 16, 12)
    for iid, box in zip(slot_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        x0, y0, x1, y1 = shop.resolve_box(box, w, h, anchor="center")
        frame[y0:y1, x0:x1] = cv2.resize(_decode_item(iid), (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    return frame


def test_anchor_fingerprint_tolerates_tab_switch_and_catches_cold_bg_close():
    # 模拟商店顶栏：深青蓝底 + 局部文字/金线
    header = np.full((46, 582, 3), (32, 22, 10), np.uint8)
    header[:3, :] = (40, 140, 185)  # 顶金线
    header[14:32, 30:110] = (180, 210, 225)  # 选中标签高亮
    fp = shop.anchor_fingerprint(header)
    assert fp is not None

    # 切页签（局部高亮换到中间，其余 85%+ 顶栏不变）→ 必须继续判为开店
    switched = header.copy()
    switched[14:32, 30:110] = (32, 22, 10)
    switched[14:32, 220:300] = (180, 210, 225)
    assert shop.anchor_matches_fingerprint(switched, fp) is True

    # 按 P 关店后露出嚎哭深渊冷蓝灰背景（单靠 looks_like_shop_chrome_crop 会误判 HDR 泛灰）
    cold_aram_bg = np.full((46, 582, 3), (138, 126, 114), np.uint8)
    assert shop.looks_like_shop_chrome_crop(cold_aram_bg) is True
    assert shop.anchor_matches_fingerprint(cold_aram_bg, fp) is False


def test_shop_post_scan_guard_drops_stale_frame_and_pushes_close_event(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.settings.enemy_rules = False

    events: list[bool] = []
    eng.add_shop_listener(events.append)

    open_frame = _make_shop_frame(["2503", "4645", "3089", "3102"])
    closed_strip = np.full((46, 582, 3), (235, 235, 235), np.uint8)

    # 模拟竞态：第 1 次抓顶栏(开) → 第 2 次抓全屏(开) → scan_shop 算完前玩家已按 P，第 3 次二次复核抓顶栏(关)
    call_idx = [0]

    def race_grab(rect, mask=True):
        call_idx[0] += 1
        if call_idx[0] == 1:
            return open_frame[rect.top : rect.top + rect.height, rect.left : rect.left + rect.width].copy()
        if call_idx[0] == 2:
            return open_frame.copy()
        return cv2.resize(closed_strip, (rect.width, rect.height))

    monkeypatch.setattr(capture, "grab", race_grab)
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=10.0, last_inv_scan=10.0)
    # 过期帧被直接拦下，绝不把 open=True 写进 state['shop']
    assert eng.snapshot()["shop"] is None
    assert events == []

    # 正常开店 → 再模拟关店后露出冷蓝冰面 → 顶栏指纹秒识别关店并立即直推 False 事件
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: open_frame[rect.top : rect.top + rect.height, rect.left : rect.left + rect.width].copy(),
    )
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=11.0, last_inv_scan=11.0)
    assert eng.snapshot()["shop"] is not None
    assert events == [True]

    cold_aram_bg = np.full((1080, 1920, 3), (138, 126, 114), np.uint8)
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: cold_aram_bg[rect.top : rect.top + rect.height, rect.left : rect.left + rect.width].copy(),
    )
    # 距离上次全屏扫仅 0.03s（远小于 0.24s rescan_gap），顶栏指纹探针照样立刻清店！
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=11.03, last_full_shop=11.0, last_inv_scan=11.0)
    assert eng.snapshot()["shop"] is None
    assert events == [True, False]
    eng.stop()


def test_reroll_state_stops_recommending_reroll_on_spent_slot_and_points_to_other_slot(store, tmp_path):
    # 使用同一张英雄的 3 张低胜率卡测试已重随逻辑
    class _WeakStore:
        heroes = {"17": {"id": "17", "name": "提莫", "roles": ["marksman"]}}
        augments = {
            "A": {"id": "A", "name": "低胜卡A", "rarity": "gold"},
            "B": {"id": "B", "name": "低胜卡B", "rarity": "gold"},
            "C": {"id": "C", "name": "低胜卡C", "rarity": "gold"},
            "D": {"id": "D", "name": "极弱卡D", "rarity": "gold"},
        }
        ranks = {"augments": {}}
        static = {"patch": "16.23"}

        def hero(self, hid, allow_network=False):
            return {"id": hid, "augments": [], "date": "2026-12-06"}

        def win_data(self, hid, allow_network=False):
            return {
                "sample_win": 0.50,
                "label": "全体",
                "patch": "16.23",
                "augments": {
                    "A": {"win": 0.480, "games": 2000},  # -1.74pp（相对最好但低于基准）
                    "B": {"win": 0.460, "games": 2000},  # -3.48pp
                    "C": {"win": 0.450, "games": 2000},  # -4.35pp
                    "D": {"win": 0.440, "games": 2000},  # -5.22pp
                },
            }

        def excluded_augments(self):
            return set()

        def status(self):
            return {}

    st = _WeakStore()
    # 1) 卡位 0 已经重随成极弱卡 D，但卡位 2（低胜卡 C）还没重随
    ev1 = recommend.evaluate(st, "17", ["D", "A", "C"], rerolled_columns=[True, False, False])
    assert ev1["slots"][0]["rerolled"] is True
    assert ev1["slots"][0]["verdict"] == "rerolled_low"  # 不再标 reroll（可考虑刷新）
    assert ev1["slots"][0]["reroll_alt_hint"] == "可改重随「低胜卡C」"
    assert ev1["slots"][2]["verdict"] == "reroll"  # 未重随的 C 仍可刷新
    assert "建议重随未刷新的" in ev1["advice"]
    assert "低胜卡C" in ev1["advice"]

    # 2) 三张全部都已重随 → 不再建议刷新，直接让玩家拿相对最好的 A
    ev2 = recommend.evaluate(st, "17", ["D", "A", "C"], rerolled_columns=[True, True, True])
    assert ev2["slots"][0]["verdict"] == "rerolled_low"
    assert ev2["slots"][2]["verdict"] == "rerolled_low"
    assert "均已重随" in ev2["advice"]
    assert "可考虑刷新" not in ev2["advice"]
    assert "低胜卡A" in ev2["advice"]

    # 3) Engine._on_offer 自动识别单列换卡为已重随，整组 3 列同时换卡时重置
    eng = Engine(Settings(check_data_updates=False), home=tmp_path, store=st)
    eng._set(phase="ingame", hero_id="17")
    boxes = [(440, 420, 750, 470), (810, 420, 1120, 470), (1180, 420, 1490, 470)]
    eng._on_offer(Offer(["B", "A", "C"], [], [], boxes))
    assert eng.snapshot()["offer"]["rerolled_columns"] == (False, False, False)

    # 玩家重随第 0 列：B -> D
    eng._on_offer(Offer(["D", "A", "C"], [], [], boxes))
    snap = eng.snapshot()
    assert snap["offer"]["rerolled_columns"] == (True, False, False)
    assert snap["evaluation"]["slots"][0]["verdict"] == "rerolled_low"
    assert snap["evaluation"]["slots"][0]["reroll_alt_hint"] == "可改重随「低胜卡C」"

    # BadgeLayer 对已重随低胜率卡显示「偏弱 · 已重随」及「可改重随「低胜卡C」」
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import overlay

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    layer = overlay.BadgeLayer()
    try:
        layout = layer._badge_layout(snap)
        by_idx = {r["index"]: (lbl, lines) for r, lbl, _col, lines, *_ in layout}
        assert by_idx[0][0] == "偏弱 · 已重随"
        assert "可改重随「低胜卡C」" in by_idx[0][1]
        assert by_idx[2][0] == "可考虑刷新"
    finally:
        layer.close()
        layer.deleteLater()
        app.processEvents()
        eng.stop()
