"""P0-1 至 P0-5 回归测试（对应 docs/DELIVERY_NEXT_PHASE.md 审查交付清单）。

覆盖：
- P0-1: test_shop_close_keeps_inventory, test_new_game_clears_inventory, test_closed_shop_low_frequency_inventory_scan
- P0-2: test_shop_single_frame_miss_keeps_slots, test_shop_persistent_miss_clears_after_window
- P0-3: test_scoreboard_partial_does_not_drop_manual_enemies
- P0-4: test_loading_votes_keep_physical_slots
- P0-5: test_aux_tick_never_touches_shop_state
"""

from __future__ import annotations

import base64
import os
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex import item_rules
from lolhex.config import Settings
from lolhex.data.icons import bundled_icons
from lolhex.engine import Engine
from lolhex.vision import capture, loading, portraits, scoreboard as sb_mod, shop, window


def _decode_item(iid: str) -> np.ndarray:
    raw_items = bundled_icons().get("item") or {}
    assert iid in raw_items
    img = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    return img


def _paste_resolved(
    canvas: np.ndarray,
    icon: np.ndarray,
    rel_box: tuple[float, float, float, float],
    *,
    anchor: str = "center",
    hud_scale: float = 1.0,
) -> None:
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = shop.resolve_box(rel_box, w, h, anchor=anchor, hud_scale=hud_scale)
    canvas[y0:y1, x0:x1] = cv2.resize(icon, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)


def _make_shop_frame(
    slot_ids: list[str],
    owned_ids: list[str] = (),
    *,
    w: int = 1920,
    h: int = 1080,
    chrome_open: bool = True,
) -> np.ndarray:
    frame = np.full((h, w, 3), (180, 180, 180), np.uint8)
    ax0, ay0, ax1, ay1 = shop.resolve_box(shop.DEFAULT_LAYOUT.anchor_box, w, h, anchor="center")
    frame[ay0:ay1, ax0:ax1] = (28, 20, 14) if chrome_open else (230, 230, 230)
    gx0, gy0, gx1, gy1 = shop.resolve_box(shop.DEFAULT_LAYOUT.grid_region, w, h, anchor="center")
    frame[gy0:gy1, gx0:gx1] = (20, 16, 12) if chrome_open else (220, 220, 220)
    for iid, box in zip(slot_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        _paste_resolved(frame, _decode_item(iid), box, anchor="center")
    for iid, box in zip(owned_ids, shop.DEFAULT_LAYOUT.inventory_boxes):
        _paste_resolved(frame, _decode_item(iid), box, anchor="bottom")
    return frame


# ==================== P0-1：关店保留已购进度 & 新局清空背包 ====================


def test_shop_close_keeps_inventory(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import mainwindow
    from lolhex.ui.overlay import ControlPanel

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")  # 阿狸：#1 黯炎火炬(2503) → #2 影焰(4645)

    open_frame = _make_shop_frame(["2503", "4645", "3089", "3102"], owned_ids=["2503"])
    res = eng.scan_shop(open_frame, (0, 0), anchor_reader=None)
    assert res is not None and res["open"] is True
    assert eng.snapshot()["inventory"]["confirmed"] == ["2503"]
    assert eng.snapshot()["inventory"]["stable"] is True

    # 模拟关闭商店（顶栏变为非商店亮色画面）
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: np.full((rect.height, rect.width, 3), (235, 235, 235), np.uint8),
    )
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=20.0, last_inv_scan=20.0)

    snap = eng.snapshot()
    assert snap["shop"] is None
    assert snap["inventory"]["confirmed"] == ["2503"]

    # 默认 shop_recommendations() 也从 state["inventory"]["confirmed"] 读取，不退回出门阶段
    rec = eng.shop_recommendations("103")
    assert rec is not None
    assert rec["build_stage"] == "core_2"
    assert rec["next_recommended_id"] == "4645"

    # 固定出装浮窗面板与主窗口出装卡在关店后都保持二件合成阶段与影焰合成件提示
    panel = ControlPanel(eng)
    mw = mainwindow.MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    try:
        panel.expanded = True
        panel.update_from(snap)
        assert "二件合成" in panel.info.text()
        assert "影焰" in panel.info.text()

        mw.show()
        mw.refresh()
        app.processEvents()
        # BuildsBoard 签名中的 live_owned 应包含 2503
        assert mw.builds_board._last_sig is not None
        assert "2503" in mw.builds_board._last_sig[8]
    finally:
        panel.close()
        panel.deleteLater()
        mw.hide()
        mw.deleteLater()
        eng.stop()
        app.processEvents()


def test_new_game_clears_inventory(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    open_frame = _make_shop_frame(["2503", "4645", "3089", "3102"], owned_ids=["2503"])
    assert eng.scan_shop(open_frame, (0, 0), anchor_reader=None) is not None
    assert eng.snapshot()["inventory"]["confirmed"] == ["2503"]

    # 对局结束 / 新局重置必须清空上一局背包状态
    eng._on_game_end()
    snap = eng.snapshot()
    assert snap["inventory"]["confirmed"] == []
    assert snap["inventory"]["candidate"] == []
    assert snap["shop"] is None
    rec = eng.shop_recommendations("103")
    assert rec is not None and rec["build_stage"] == "start"
    eng.stop()


def test_closed_shop_low_frequency_inventory_scan(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.settings.enemy_rules = False

    # 关店画布：顶栏亮色非商店，但底部装备栏有已购 2503 与 4645
    full_frame = _make_shop_frame([], owned_ids=["2503", "4645"], chrome_open=False)
    grabs = []

    def fake_grab(rect, mask=True):
        grabs.append((rect.left, rect.top, rect.width, rect.height, mask))
        return full_frame[rect.top : rect.top + rect.height, rect.left : rect.left + rect.width].copy()

    monkeypatch.setattr(capture, "grab", fake_grab)
    _, _, last_inv = eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=5.0, last_inv_scan=0.0)
    assert last_inv == 5.0
    assert eng.snapshot()["shop"] is None
    assert eng.snapshot()["inventory"]["confirmed"] == ["2503", "4645"]
    # 只抓了顶栏条带 + 底部小装备条带，绝不抓全屏 1920×1080
    assert len(grabs) == 2
    assert all(w < 900 and h < 200 and m is False for _, _, w, h, m in grabs)
    eng.stop()


# ==================== P0-2：商店低质量帧防抖与容错窗口 ====================


def test_shop_single_frame_miss_keeps_slots(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    target_ids = ["2503", "4645", "3089", "3102"]

    good_frame = _make_shop_frame(target_ids, owned_ids=["2503"], chrome_open=True)
    degraded_frame = _make_shop_frame(["2503"], owned_ids=[], chrome_open=True)  # 顶栏仍命中，但仅剩 1 个格子

    r1 = eng.scan_shop(good_frame, (0, 0), anchor_reader=None)
    assert r1 is not None and r1["open"] is True and r1["quality"] == "ok"
    assert {s["item_id"] for s in r1["slots"]} == set(target_ids)
    assert eng.snapshot()["inventory"]["confirmed"] == ["2503"]

    # 低质量第 1 帧：返回 open=True, quality="degraded"，保留全部 4 个稳定装备格与已确认背包
    r2 = eng.scan_shop(degraded_frame, (0, 0), anchor_reader=None)
    assert r2 is not None and r2["open"] is True and r2["quality"] == "degraded"
    assert {s["item_id"] for s in r2["slots"]} == set(target_ids)
    assert eng.snapshot()["inventory"]["confirmed"] == ["2503"]

    # 低质量第 2 帧（仍在默认 hold_misses=2 容错窗口内）：继续保持稳定
    r3 = eng.scan_shop(degraded_frame, (0, 0), anchor_reader=None)
    assert r3 is not None and r3["open"] is True and r3["quality"] == "degraded"
    assert {s["item_id"] for s in r3["slots"]} == set(target_ids)

    # 恢复正常帧：quality 回到 "ok"
    r4 = eng.scan_shop(good_frame, (0, 0), anchor_reader=None)
    assert r4 is not None and r4["open"] is True and r4["quality"] == "ok"
    assert {s["item_id"] for s in r4["slots"]} == set(target_ids)
    eng.stop()


def test_shop_persistent_miss_clears_after_window(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    target_ids = ["2503", "4645", "3089", "3102"]

    good_frame = _make_shop_frame(target_ids, owned_ids=["2503"], chrome_open=True)
    occluded_frame = _make_shop_frame([], owned_ids=[], chrome_open=True)

    assert eng.scan_shop(good_frame, (0, 0), anchor_reader=None) is not None
    # 1 帧、2 帧低质量仍在容错窗内 → 保持
    assert eng.scan_shop(occluded_frame, (0, 0), anchor_reader=None)["quality"] == "degraded"
    assert eng.scan_shop(occluded_frame, (0, 0), anchor_reader=None)["quality"] == "degraded"
    # 第 3 帧超过 hold_misses=2 容错窗 → 清除商店实时视图，但保留已确认背包
    assert eng.scan_shop(occluded_frame, (0, 0), anchor_reader=None) is None
    snap = eng.snapshot()
    assert snap["shop"] is None
    assert snap["inventory"]["confirmed"] == ["2503"]
    eng.stop()


# ==================== P0-3：记分板部分结果不覆盖高优先级阵容 ====================


def _make_scoreboard_frame(
    eng: Engine,
    ally_ids: list[str],
    enemy_slot_map: dict[int, str],
    enemy_items: dict[int, list[str]] | None = None,
) -> np.ndarray:
    bundled_h = portraits.hero_icons()
    frame = np.full((1080, 1920, 3), (120, 120, 120), np.uint8)
    hx0, hy0, hx1, hy1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.header_box, 1920, 1080, anchor="center")
    frame[hy0:hy1, hx0:hx1] = (43, 33, 14)
    for hid, box in zip(ally_ids, sb_mod.DEFAULT_LAYOUT.ally_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box, anchor="center")
    for slot, hid in enemy_slot_map.items():
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, sb_mod.DEFAULT_LAYOUT.enemy_portraits[slot], anchor="center")
    for slot, iids in (enemy_items or {}).items():
        for idx, iid in enumerate(iids[:6]):
            _paste_resolved(frame, _decode_item(iid), sb_mod.DEFAULT_LAYOUT.enemy_items[slot][idx], anchor="center")
    return frame


def test_scoreboard_partial_does_not_drop_manual_enemies(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng._ensure_item_bank()
    eng._ensure_hero_bank()

    manual_five = ["99", "1", "63", "516", "51"]
    prof0 = eng.set_enemies(manual_five, source="manual")
    assert prof0 is not None and prof0["source"] == "manual"
    assert [h["hero_id"] for h in prof0["heroes"]] == manual_five

    # 1) Tab 第一帧只认出 1 个敌人（李青 64）→ 绝不能把手动录入的 5 人替换成 1 人！
    ally_ids = ["103", "11", "67", "555", "254"]
    f_one = _make_scoreboard_frame(eng, ally_ids, {0: "64"})
    kdas1 = iter(["4/1/2", "", "", "", ""])
    snap1 = eng.scan_scoreboard(f_one, kda_reader=lambda _c: (next(kdas1, ""), 0.99))
    assert snap1 is not None and snap1["enemy_ids"] == ["64"]
    enemies_after = eng.snapshot()["enemies"]
    assert enemies_after["source"] == "manual"
    assert [h["hero_id"] for h in enemies_after["heroes"]] == manual_five

    # 2) 手动仅录入 2 人时，记分板确认后只补全空槽位，绝不删除手动英雄并保留各自来源与置信度
    eng.set_enemies(["99", "1"], source="manual")
    eng._scoreboard_tracker = None
    f_five = _make_scoreboard_frame(eng, ally_ids, {0: "99", 1: "1", 2: "63", 3: "516", 4: "51"})
    kdas2 = iter(["2/1/3", "1/2/2", "3/1/1", "0/2/5", "4/0/1"])
    eng.scan_scoreboard(f_five, kda_reader=lambda _c: (next(kdas2, ""), 0.99))
    merged = eng.snapshot()["enemies"]
    assert merged["source"] == "manual"
    by_hid = {h["hero_id"]: h for h in merged["heroes"]}
    assert set(by_hid) == {"99", "1", "63", "516", "51"}
    assert by_hid["99"]["source"] == "manual" and by_hid["1"]["source"] == "manual"
    assert by_hid["63"]["source"] == "scoreboard_ocr" and by_hid["63"]["confidence"] > 0.5

    # 3) 无手动/加载页敌方时，记分板首次仅认出 1 人不能立即写入；连续 2 帧一致后才确认写入
    eng.set_enemies(None, source="manual")
    eng._scoreboard_tracker = None
    f_partial = _make_scoreboard_frame(eng, ally_ids, {0: "64"})
    kdas3 = iter(["11/2/5", "", "", "", ""])
    eng.scan_scoreboard(f_partial, kda_reader=lambda _c: (next(kdas3, ""), 0.99))
    assert eng.snapshot()["enemies"] is None  # 第 1 帧仅 1 人，未达最低确认条件

    kdas4 = iter(["11/2/5", "", "", "", ""])
    eng.scan_scoreboard(f_partial, kda_reader=lambda _c: (next(kdas4, ""), 0.99))
    confirmed_sb = eng.snapshot()["enemies"]
    assert confirmed_sb is not None and confirmed_sb["confirmed"] is True
    assert [h["hero_id"] for h in confirmed_sb["heroes"]] == ["64"]

    # 4) 规则引擎拒绝未确认敌方集合
    stats = eng.store.shop_item_stats("103")
    unconfirmed = item_rules.enemy_profile(eng.store, manual_five, source="scoreboard_ocr", confirmed=False)
    assert item_rules.recommend_rule_items(stats, unconfirmed, hero_roles=["mage"]) == []
    eng.stop()


# ==================== P0-4：加载页投票保留物理卡槽 0–4 ====================


def test_loading_votes_keep_physical_slots(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    bundled_h = portraits.hero_icons()
    ids = ["99", "63", "134", "516", "51"]
    bank_icons = {
        hid: cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        for hid in ids
    }
    bank = portraits.IconBank(bank_icons)

    # 第 1 帧缺槽位 1（63 遮挡/皮肤未识别）
    frame1 = np.zeros((1080, 1920, 3), np.uint8)
    for idx in (0, 2, 3, 4):
        _paste_resolved(frame1, bank_icons[ids[idx]], loading.ENEMY_PORTRAITS[idx], anchor="center")
    slots1 = loading.read_enemies(frame1, bank)
    assert [s["slot"] for s in slots1] == [0, 1, 2, 3, 4]
    assert [s["hero_id"] for s in slots1] == ["99", None, "134", "516", "51"]

    # 第 2 帧缺槽位 3（516 头像失败，槽位 1 用名称 OCR 兜底写入同一物理槽位）
    frame2 = np.zeros((1080, 1920, 3), np.uint8)
    for idx in (0, 2, 4):
        _paste_resolved(frame2, bank_icons[ids[idx]], loading.ENEMY_PORTRAITS[idx], anchor="center")
    ocr_calls = []

    def fake_name_reader(_crop):
        idx = len(ocr_calls)
        ocr_calls.append(idx)
        # 仅缺失槽位 1 和 3 会调用名称 OCR：槽位 1 读出 63，槽位 3 漏检返回 None
        return "63" if idx == 0 else None

    slots2 = loading.read_enemies(frame2, bank, name_reader=fake_name_reader)
    assert len(ocr_calls) == 2
    assert [s["hero_id"] for s in slots2] == ["99", "63", "134", None, "51"]
    assert slots2[1]["source"] == "name_ocr" and slots2[0]["source"] == "portrait"

    # 两帧合并投票：槽位绝不前移，最终按物理槽位 0–4 排齐全部 5 人
    tracker = loading.LoadingTracker(confirm_frames=2, min_heroes=3)
    assert tracker.observe(slots1) is None
    locked = tracker.observe(slots2)
    assert locked == ids
    assert [d["slot"] for d in tracker.slot_details] == [0, 1, 2, 3, 4]
    assert [d["hero_id"] for d in tracker.slot_details] == ids

    # confirm_frames=1 时单帧认齐 5 人立即冻结
    fast_tracker = loading.LoadingTracker(confirm_frames=1, min_heroes=3)
    frame_full = np.zeros((1080, 1920, 3), np.uint8)
    for idx, hid in enumerate(ids):
        _paste_resolved(frame_full, bank_icons[hid], loading.ENEMY_PORTRAITS[idx], anchor="center")
    assert fast_tracker.observe(loading.read_enemies(frame_full, bank)) == ids
    assert fast_tracker.done is True
    eng.stop()


# ==================== P0-5：_aux_ingame_tick 绝不扫描或修改商店状态 ====================


def test_aux_tick_never_touches_shop_state(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.settings.enemy_rules = True

    existing_shop = {
        "open": True,
        "quality": "ok",
        "slots": [{"item_id": "2503", "box": (400, 400, 440, 440)}],
        "owned_items": ["2503"],
    }
    eng._set(shop=existing_shop)

    scan_shop_called = []
    monkeypatch.setattr(eng, "scan_shop", lambda *a, **k: scan_shop_called.append(1))
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: np.full((rect.height, rect.width, 3), (235, 235, 235), np.uint8),
    )

    # 即使敌方头像库已就绪且抓到全亮非商店画面，_aux_ingame_tick 也绝不调用 scan_shop() 或清空 state["shop"]
    eng._ensure_hero_bank()
    eng._last_aux_scan = 0.0
    eng._aux_ingame_tick(window.Rect(0, 0, 1920, 1080))
    assert scan_shop_called == []
    assert eng.snapshot()["shop"] == existing_shop

    # enemy_rules 关闭时 _aux_ingame_tick 甚至不做任何截屏
    grabs = []
    eng.settings.enemy_rules = False
    monkeypatch.setattr(capture, "grab", lambda rect, mask=True: grabs.append(1))
    eng._last_aux_scan = 0.0
    eng._aux_ingame_tick(window.Rect(0, 0, 1920, 1080))
    assert grabs == []
    assert eng.snapshot()["shop"] == existing_shop
    eng.stop()
