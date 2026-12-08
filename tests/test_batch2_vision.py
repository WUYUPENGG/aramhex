"""Batch 2 端到端测试：E1 选人队友 ID、C 加载页敌方识别、B 商店装备框选与 ShopLayer 绘制。"""
from __future__ import annotations

import base64
import os
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex.config import Settings
from lolhex.data.icons import bundled_icons
from lolhex.engine import Engine
from lolhex.vision import loading, portraits, shop, teammates
from lolhex.vision.ocr import TextLine


def _paste(canvas: np.ndarray, icon: np.ndarray, rel_box: tuple[float, float, float, float]) -> None:
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = [int(v * s) for v, s in zip(rel_box, (w, h, w, h))]
    canvas[y0:y1, x0:x1] = cv2.resize(icon, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)


# ==================== E1：选人聊天框队友 ID ====================


def test_teammates_parse_multiframe_vote_and_freeze(tmp_path):
    lines_f1 = [
        TextLine("暗影岛茶话会 # 5120 加入了房间", 0.96, (0, 0, 100, 20)),
        TextLine("[12:03] 大乱斗只玩软辅#8842 加入了大厅", 0.92, (0, 22, 100, 42)),
        TextLine("Il1O0易错名#2049 加入了房间", 0.74, (0, 44, 100, 64)),
        TextLine("PlayerFour#9999 joined the lobby", 0.91, (0, 66, 100, 86)),
        TextLine("暗影岛茶话会：这把打团", 0.98, (0, 88, 100, 108)),  # 普通聊天应忽略
    ]
    lines_f2 = [
        TextLine("暗影岛茶话会#5120 加入了房间", 0.97, (0, 0, 100, 20)),
        TextLine("大乱斗只玩软辅#8842 加入了大厅", 0.94, (0, 22, 100, 42)),
        TextLine("I1100易错名#2049 加入了房间", 0.78, (0, 44, 100, 64)),  # l/I/1 与 0/O 轻微抖动应归并
        TextLine("PlayerFour#9999 joined the lobby", 0.93, (0, 66, 100, 86)),
    ]

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    img = np.zeros((1080, 1920, 3), np.uint8)
    calls = []

    def fake_detect(_crop):
        calls.append(1)
        return lines_f1 if len(calls) == 1 else lines_f2

    mates1, st1 = eng.scan_teammates(img, detect=fake_detect)
    assert st1 == "scanning" and len(mates1) == 4
    assert mates1[0]["raw_name"] == "暗影岛茶话会#5120"
    assert mates1[2]["uncertain"] is True
    assert all(m["rating"] is None for m in mates1)

    # 验证小字增强预处理：2× 放大与对比度拉伸
    raw_chat = np.full((60, 120, 3), 20, np.uint8)
    raw_chat[20:40, 20:100] = 180
    up = teammates.preprocess_chat(raw_chat, scale=2.0)
    assert up.shape == (120, 240, 3) and int(up.max()) == 255 and int(up.min()) == 0

    mates2, st2 = eng.scan_teammates(img, detect=fake_detect)
    assert st2 == "cached" and len(mates2) == 4 and len(calls) == 2

    # 冻结后继续调用：零 OCR 消耗
    mates3, st3 = eng.scan_teammates(img, detect=fake_detect)
    assert st3 == "cached" and mates3 == mates2 and len(calls) == 2

    # rescan_teammates 后重新扫描
    eng.rescan_teammates()
    _, st4 = eng.scan_teammates(img, detect=fake_detect)
    assert st4 == "scanning" and len(calls) == 3

    # 国服实机 OCR 容错：「聊大」错字与 WeGame 带 #编号 发言前缀
    assert teammates.parse_join_line("听过许多大道理#72642加入了队伍聊大") == "听过许多大道理#72642"
    assert teammates.parse_join_line("生气了吗没有啊#61717：101资料站-沃利贝尔海克斯") == "生气了吗没有啊#61717"
    assert teammates.parse_join_line("NWS、CRanZz1Y #67629：101资料站-韦鲁斯") == "NWS、CRanZz1Y#67629"
    assert teammates.parse_join_line("普通玩家：不带编号的闲聊") is None


# ==================== C：加载界面敌方 5 人识别 ====================


def test_loading_enemies_portrait_match_and_rule_activation(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")  # 阿狸
    bundled_h = portraits.hero_icons()
    # 3 AP + 1 Tank + 1 Marksman：拉克丝 99、布兰德 63、辛德拉 134、奥恩 516、凯特琳 51
    enemy_ids = ["99", "63", "134", "516", "51"]
    bank_icons = {}
    for hid in enemy_ids:
        alias = eng.store.heroes[hid]["alias"]
        img = cv2.imdecode(np.frombuffer(bundled_h[alias], np.uint8), cv2.IMREAD_COLOR)
        assert img is not None
        bank_icons[hid] = img
    eng._icon_bank = portraits.IconBank(bank_icons)

    frame = np.zeros((1080, 1920, 3), np.uint8)
    for hid, box in zip(enemy_ids, loading.ENEMY_PORTRAITS):
        _paste(frame, bank_icons[hid], box)

    # 第 1 帧记录投票，第 2 帧确认锁定并写入 enemies
    assert eng.scan_loading_enemies(frame) is None
    profile = eng.scan_loading_enemies(frame)
    assert profile is not None
    assert profile["source"] == "loading_ocr"
    assert [h["hero_id"] for h in profile["heroes"]] == enemy_ids
    assert profile["profile"]["ap_count"] == 3

    # 自动联动规则出装并显式带非统计声明
    rec = eng.shop_recommendations("103")
    assert rec and rec["rule_adjustments"]
    assert all(r["source"] == "rule" and "非统计" in r["disclaimer"] for r in rec["rule_adjustments"])


def test_loading_enemies_falls_back_to_name_reader():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    names = ["99", "63", "134", "516", "51"]
    it = iter(names)
    found = loading.read_enemies(frame, bank=None, name_reader=lambda _crop: next(it, None))
    assert [s["slot"] for s in found] == [0, 1, 2, 3, 4]
    assert [s["hero_id"] for s in found] == names
    assert all(s["source"] == "name_ocr" for s in found)


# ==================== B：商店装备识别 + ShopLayer 绘制 ====================


def test_shop_item_bank_engine_scan_and_shoplayer_paint(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QColor, QImage
    from lolhex.ui.overlay import ShopLayer
    from lolhex.vision import window

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")  # 阿狸
    eng.set_enemies(["99", "63", "134", "516", "51"], source="loading_ocr")

    raw_items = bundled_icons().get("item") or {}
    # 黯炎火炬(2503)、影焰(4645)、灭世者的死亡之帽(3089)、女妖面纱(3102)
    target_ids = ["2503", "4645", "3089", "3102"]
    decoded = {}
    for iid in target_ids:
        assert iid in raw_items
        decoded[iid] = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)

    # 合成 1920×1080 商店画面：前 4 格放这 4 件装备，底部装备栏放 2503（模拟已购第 1 件）
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for iid, box in zip(target_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        _paste(frame, decoded[iid], box)
    _paste(frame, decoded["2503"], shop.DEFAULT_LAYOUT.inventory_boxes[0])

    # 锚点识别返回非商店文字 → 判定关闭
    assert eng.scan_shop(frame, anchor_reader=lambda _c: ("战绩面板", 0.9)) is None
    assert eng.snapshot()["shop"] is None

    # 锚点识别返回「商店」→ 识别出 4 个格子 + 已购 2503，自动把下一件推进到 4645，并标出规则推荐 3102
    res = eng.scan_shop(frame, (0, 0), anchor_reader=lambda _c: ("装备商店", 0.95))
    assert res is not None and res["open"] is True
    assert "2503" in res["owned_items"]
    by_id = {s["item_id"]: s for s in res["slots"]}
    assert set(by_id) == set(target_ids)
    assert by_id["2503"]["owned"] is True
    assert by_id["4645"]["is_next"] is True
    assert by_id["3102"]["source"] == "rule"
    assert "非统计" in (by_id["3102"]["disclaimer"] or "")

    # 验证 ShopLayer 透明层能正确渲染绿框（下一件）与琥珀框（规则推荐），且不遮挡图标中心
    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    layer = ShopLayer()
    published = []
    monkeypatch.setattr(window, "set_drawn", lambda key, rects: published.append((key, rects)))
    try:
        layer.update_from(eng.snapshot(), window.Rect(0, 0, 1920, 1080))
        app.processEvents()
        assert layer.isVisible()
        img = QImage(1920, 1080, QImage.Format_ARGB32)
        img.fill(0)
        layer.render(img)
        shop_masks = [rects for key, rects in published if key == "ShopLayer" and rects]
        assert shop_masks and len(shop_masks[-1]) >= 10
        # 4645 格子的上边框应出现绿色像素，3102 格子的上边框应出现琥珀色像素
        bx0, by0, bx1, _ = by_id["4645"]["box"]
        rx0, ry0, rx1, _ = by_id["3102"]["box"]
        c_next = img.pixelColor((bx0 + bx1) // 2, by0 - 2)
        c_rule = img.pixelColor((rx0 + rx1) // 2, ry0 - 2)
        assert c_next.green() > 180 and c_next.alpha() > 200
        assert c_rule.red() > 200 and c_rule.green() > 150 and c_rule.alpha() > 200
    finally:
        layer.close()
        app.processEvents()


def test_mainwindow_shows_and_copies_teammates(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import mainwindow

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    monkeypatch.setattr(mainwindow.QMessageBox, "information", staticmethod(lambda *a, **k: None))
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng._set(
        phase="client",
        champ_select={
            "bench": [],
            "team": [],
            "teammates": [
                {"raw_name": "玩家甲#1001", "confidence": 0.95, "frames": 2, "uncertain": False, "rating": None},
                {"raw_name": "玩家乙#2002", "confidence": 0.72, "frames": 1, "uncertain": True, "rating": None},
            ],
            "teammates_status": "cached",
        },
    )
    w = mainwindow.MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    try:
        w.show()
        w.refresh()
        assert w.cs_label.isVisible()
        assert w.teammate_bar.isVisible()
        assert "玩家甲#1001" in w.cs_label.text()
        assert "玩家乙#2002(?)" in w.cs_label.text()
        assert w.copy_teammates() == 2
        assert PySide6.QApplication.clipboard().text() == "玩家甲#1001\n玩家乙#2002"
        # 手工改掉一个 OCR 错字后复制，应复制修正后的文本
        w.teammate_edit.setText("玩家甲#1001, 玩家乙修正#2002")
        assert w.copy_teammates() == 2
        assert PySide6.QApplication.clipboard().text() == "玩家甲#1001\n玩家乙修正#2002"
    finally:
        w.hide()
        w.deleteLater()
        eng.stop()
        app.processEvents()


def test_control_panel_shows_teammates_copy_and_enemy_rules(tmp_path):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui.overlay import ControlPanel

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.set_enemies(["99", "1", "63", "516", "51"], source="loading_ocr")
    eng._set(
        phase="client",
        champ_select={
            "bench": [],
            "team": [],
            "teammates": [
                {"raw_name": "听过许多大道理#72642", "confidence": 0.97, "frames": 2, "uncertain": False, "rating": None},
                {"raw_name": "二师兄威武#29987", "confidence": 0.99, "frames": 2, "uncertain": False, "rating": None},
            ],
            "teammates_status": "cached",
        },
    )
    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        panel.update_from(eng.snapshot())
        assert not panel.mate_bar.isHidden()
        assert "听过许多大道理#72642" in panel.mate_label.text()
        assert "阵容提示（规则·非统计）" in panel.info.text()
        panel._copy_teammates()
        assert PySide6.QApplication.clipboard().text() == "听过许多大道理#72642\n二师兄威武#29987"
    finally:
        panel.close()
        panel.deleteLater()
        eng.stop()
        app.processEvents()


def test_shop_view_cache_and_batch_classify(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    raw_items = bundled_icons().get("item") or {}
    target_ids = ["2503", "4645", "3089", "3102"]
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for iid, box in zip(target_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        icon = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
        _paste(frame, icon, box)
    icon0 = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items["2503"]), np.uint8), cv2.IMREAD_COLOR)
    _paste(frame, icon0, shop.DEFAULT_LAYOUT.inventory_boxes[0])

    r1 = eng.scan_shop(frame, (0, 0), anchor_reader=lambda _c: ("所有物品", 0.99))
    assert r1 and len(r1["slots"]) == 4 and "2503" in r1["owned_items"]
    assert eng._shop_view_cache.misses == 1 and eng._shop_view_cache.hits == 0

    # 同一视图第二次扫描直接命中 ShopViewCache
    r2 = eng.scan_shop(frame, (0, 0), anchor_reader=lambda _c: ("所有物品", 0.99))
    assert r2 and len(r2["slots"]) == 4 and eng._shop_view_cache.hits == 1


def test_hero_ranking_board_back_button_and_augment_icons(tmp_path):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import mainwindow

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    tier_rows = eng.hero_tier_list()
    assert len(tier_rows) >= 150
    assert tier_rows[0]["rank"] == 1 and tier_rows[0]["grade"] == "S"

    w = mainwindow.MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    try:
        w.show()
        w.tabs.setCurrentIndex(3)
        w.refresh()
        assert w.ranking_board.table.rowCount() == len(tier_rows)
        assert not w.btn_back_hero.isVisible()

        # 从排行页进入英雄详情 → 自动切回出装页并显示「← 返回」按钮
        w._open_hero_detail("103", from_tab=3)
        assert w.tabs.currentIndex() == 0
        assert not w.btn_back_hero.isHidden()
        assert eng.snapshot()["hero_id"] == "103"

        # 点击「← 返回」→ 清除当前英雄并退回排行页
        w.btn_back_hero.click()
        assert eng.snapshot()["hero_id"] is None
        assert w.tabs.currentIndex() == 3
        assert w.btn_back_hero.isHidden()
    finally:
        w.hide()
        w.deleteLater()
        eng.stop()
        app.processEvents()


def _paste_resolved(canvas: np.ndarray, icon: np.ndarray, rel_box: tuple[float, float, float, float], *, anchor: str = "center", hud_scale: float = 1.0) -> None:
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = shop.resolve_box(rel_box, w, h, anchor=anchor, hud_scale=hud_scale)
    canvas[y0:y1, x0:x1] = cv2.resize(icon, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)


@pytest.mark.parametrize("size", [(3440, 1440), (2560, 1600)])
def test_shop_and_loading_multi_aspect_ultrawide_and_16_10(tmp_path, size):
    w, h = size
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    raw_items = bundled_icons().get("item") or {}
    target_ids = ["2503", "4645", "3089", "3102"]
    decoded = {
        iid: cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
        for iid in target_ids
    }

    # 合成超宽屏(21:9) / 16:10 画布：顶栏深蓝黑面板 + 居中商店格子 + 底部居中已购栏
    frame = np.full((h, w, 3), (180, 180, 180), np.uint8)
    ax0, ay0, ax1, ay1 = shop.resolve_box(shop.DEFAULT_LAYOUT.anchor_box, w, h, anchor="center")
    frame[ay0:ay1, ax0:ax1] = (28, 20, 14)
    gx0, gy0, gx1, gy1 = shop.resolve_box(shop.DEFAULT_LAYOUT.grid_region, w, h, anchor="center")
    frame[gy0:gy1, gx0:gx1] = (20, 16, 12)
    for iid, box in zip(target_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        _paste_resolved(frame, decoded[iid], box, anchor="center")
    _paste_resolved(frame, decoded["2503"], shop.DEFAULT_LAYOUT.inventory_boxes[0], anchor="bottom")

    bank = eng._ensure_item_bank()
    res = shop.read_shop(frame, bank, (0, 0), anchor_reader=None)
    assert res["open"] is True
    assert {s["item_id"] for s in res["slots"]} == set(target_ids)
    assert "2503" in res["owned_items"]
    assert res["timing_ms"]["total"] >= 0.0

    # 加载界面敌方 5 人在 21:9 / 16:10 下也应居中命中
    bundled_h = portraits.hero_icons()
    enemy_ids = ["99", "63", "134", "516", "51"]
    bank_icons = {
        hid: cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        for hid in enemy_ids
    }
    pbank = portraits.IconBank(bank_icons)
    lframe = np.zeros((h, w, 3), np.uint8)
    for hid, box in zip(enemy_ids, loading.ENEMY_PORTRAITS):
        _paste_resolved(lframe, bank_icons[hid], box, anchor="center")
    found_loading = loading.read_enemies(lframe, pbank)
    assert [s["hero_id"] for s in found_loading] == enemy_ids
    assert [s["slot"] for s in found_loading] == [0, 1, 2, 3, 4]


def test_shop_hdr_washed_out_chrome_gate_and_rejects_gameplay():
    # SDR 深蓝黑顶栏 → 通过
    sdr = np.full((54, 600, 3), (26, 18, 12), np.uint8)
    assert shop.looks_like_shop_chrome_crop(sdr) is True

    # Windows HDR 泛灰抬升冷色顶栏（OLED/Mini-LED GDI 截屏典型特征）→ 通过
    hdr = np.full((54, 600, 3), (138, 124, 114), np.uint8)
    assert shop.looks_like_shop_chrome_crop(hdr) is True

    # 亮白嚎哭深渊雪地 / 亮色界面 → 拒绝
    snow = np.full((54, 600, 3), (225, 228, 232), np.uint8)
    assert shop.looks_like_shop_chrome_crop(snow) is False

    # 暖金/橙色画面 → 拒绝
    warm = np.full((54, 600, 3), (40, 120, 210), np.uint8)
    assert shop.looks_like_shop_chrome_crop(warm) is False

    # HDR 亮度区间但高纹理杂乱战局画面 → 拒绝
    rng = np.random.default_rng(7)
    noisy = rng.integers(30, 230, size=(54, 600, 3), dtype=np.uint8)
    assert shop.looks_like_shop_chrome_crop(noisy) is False


def test_shop_hud_scale_auto_calibration(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    bank = eng._ensure_item_bank()
    raw_items = bundled_icons().get("item") or {}
    target_ids = ["2503", "4645", "3089", "3102"]
    decoded = {
        iid: cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
        for iid in target_ids
    }
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for iid, box in zip(target_ids, shop.DEFAULT_LAYOUT.grid_boxes):
        _paste_resolved(frame, decoded[iid], box, anchor="center")
    # 模拟玩家把游戏内 HUD 缩放调到 85%
    _paste_resolved(frame, decoded["2503"], shop.DEFAULT_LAYOUT.inventory_boxes[0], anchor="bottom", hud_scale=0.85)

    cache = shop.ShopViewCache()
    res = shop.read_shop(frame, bank, (0, 0), anchor_reader=lambda _c: ("所有物品", 0.99), view_cache=cache)
    assert res["open"] is True
    assert res["owned_items"] == ["2503"]
    assert res["hud_scale"] == 0.85
    assert cache.hud_scale == 0.85 and cache.hud_scale_locked is True


def test_shop_loop_top_bar_gate_skips_full_grab_when_closed(tmp_path, monkeypatch):
    from lolhex.vision import capture, window

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.settings.enemy_rules = False
    grabbed = []

    def fake_grab(rect, mask=True):
        grabbed.append((rect.width, rect.height, mask))
        return np.full((rect.height, rect.width, 3), (230, 230, 230), np.uint8)

    monkeypatch.setattr(capture, "grab", fake_grab)
    # 关店状态下仅抓取顶栏极小条带（mask=False），绝不触发全屏 1920×1080 截屏
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=10.0, last_inv_scan=10.0)
    assert len(grabbed) == 1
    assert grabbed[0][0] < 900 and grabbed[0][1] < 100 and grabbed[0][2] is False

    # 顶栏变为深蓝黑商店条后，立刻触发全屏抓帧（mask=False）
    grabbed.clear()
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: (grabbed.append((rect.width, rect.height, mask)), np.full((rect.height, rect.width, 3), (26, 18, 12), np.uint8))[1],
    )
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=11.0, last_inv_scan=11.0)
    assert len(grabbed) == 2
    assert grabbed[1] == (1920, 1080, False)


def test_teammate_profile_notebook_summary_and_cards(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex import teammate_profile
    from lolhex.ui import mainwindow
    from lolhex.ui.overlay import ControlPanel

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)

    # 外部 API 默认关闭（不上传队友 ID）
    assert teammate_profile.configured_endpoint(eng.settings) == ""
    assert teammate_profile.fetch_external_summary("听过许多大道理#72642", "") is None

    # 模拟两局同队 → 自动累计 met_count，并支持本机快捷标签持久化
    nb = eng._notebook()
    nb.record_seen(["听过许多大道理#72642", "二师兄威武#29987"])
    nb.new_session()
    nb.record_seen(["听过许多大道理#72642"])
    eng.set_teammate_tag("听过许多大道理#72642", "稳/大腿")

    # 模拟可选外部摘要协议注入 → 自动归纳客观标签（高胜率 / 4连胜 / 高KDA / 定位偏好）
    norm = eng.update_teammate_summary("二师兄威武#29987", {
        "games": 20,
        "win_rate": 0.65,
        "kda": 4.6,
        "streak": 4,
        "top_heroes": ["杰斯", "伊泽瑞尔", "拉克丝"],
        "role_pref": "远程输出",
    })
    assert norm is not None
    tag_labels = [t["label"] for t in norm["tags"]]
    assert "高胜率" in tag_labels and "4连胜" in tag_labels and "高KDA" in tag_labels and "远程输出" in tag_labels

    # 重新加载磁盘笔记本仍保留本机标签与同队次数
    nb2 = teammate_profile.TeammateNotebook(tmp_path / "data" / "teammates_notes.json")
    info = nb2.get("听过许多大道理#72642")
    assert info["tag"] == "稳/大腿" and info["met_count"] == 2

    # 注入 champ_select 并在主窗口 BuildsBoard 名片与游戏内浮窗 ControlPanel 验证渲染
    mates = eng._notebook().enrich([
        {"raw_name": "听过许多大道理#72642", "confidence": 0.97, "frames": 2, "uncertain": False, "rating": None},
        {"raw_name": "二师兄威武#29987", "confidence": 0.78, "frames": 1, "uncertain": True, "rating": None},
    ])
    eng._set(phase="client", champ_select={"bench": [], "team": [], "teammates": mates, "teammates_status": "cached"})

    w = mainwindow.MainWindow(eng, SimpleNamespace(set_visible=lambda *a: None))
    panel = ControlPanel(eng)
    try:
        w.show()
        w.refresh()
        app.processEvents()
        # BuildsBoard 渲染了 2 张独立队友名片
        assert w.builds_board._mates_cards_lay.count() == 2
        # 一键打开外链前自动复制单人 ID
        opened = []
        monkeypatch.setattr("lolhex.ui.cards.webbrowser.open", lambda url: opened.append(url))
        w.builds_board._open_mate_lookup("听过许多大道理#72642")
        assert opened and "op.gg" in opened[0]
        assert PySide6.QApplication.clipboard().text() == "听过许多大道理#72642"

        # 浮窗队友条同时展示本机标签与外部战绩摘要
        panel.expanded = True
        panel.update_from(eng.snapshot())
        txt = panel.mate_label.text()
        assert "稳/大腿" in txt
        assert "近20场 65%" in txt
        assert "杰斯/伊泽瑞尔/拉克丝" in txt

        # 低胜率/连败/低 KDA 队友应触发桌面预警横幅与浮窗红色战绩提醒
        eng.update_teammate_summary("生气了吗没有啊#61717", {
            "games": 20,
            "win_rate": 0.35,
            "kda": 1.4,
            "streak": -4,
            "top_heroes": ["提莫", "亚索"],
        })
        mates_with_risk = eng._notebook().enrich([
            {"raw_name": "听过许多大道理#72642", "confidence": 0.97, "frames": 2, "uncertain": False, "rating": None},
            {"raw_name": "生气了吗没有啊#61717", "confidence": 0.96, "frames": 2, "uncertain": False, "rating": None},
        ])
        assert mates_with_risk[1]["alert"] is not None
        assert mates_with_risk[1]["alert"]["level"] == "high"
        assert "4连败" in mates_with_risk[1]["alert"]["reason"]
        eng._set(phase="client", champ_select={"bench": [], "team": [], "teammates": mates_with_risk, "teammates_status": "cached"})
        w.refresh()
        app.processEvents()
        # 2 张队友名片 + 1 条顶部预警横幅 = 3 个子控件
        assert w.builds_board._mates_cards_lay.count() == 3
        panel.update_from(eng.snapshot())
        ptxt = panel.mate_label.text()
        assert "🚨 避坑/秒退预警" in ptxt or "⚠ 战绩提醒" in ptxt
        assert "生气了吗没有啊#61717" in ptxt
        assert "35%" in ptxt and "4连败" in ptxt
    finally:
        w.hide()
        w.deleteLater()
        panel.close()
        panel.deleteLater()
        eng.stop()
        app.processEvents()


def test_shop_close_clears_immediately_and_overlay_pin_button_and_b1_token(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex import teammate_profile
    from lolhex.ui.overlay import ControlPanel
    from lolhex.vision import capture, window

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng.settings.enemy_rules = False

    # 1) 已开商店状态 → 顶栏变为亮色非商店画面时，_shop_loop_step 无需全屏截屏立即清空 state['shop']
    eng._set(shop={"open": True, "slots": [{"item_id": "2503", "box": (0, 0, 40, 40)}], "owned_items": []})
    grabbed = []
    monkeypatch.setattr(
        capture,
        "grab",
        lambda rect, mask=True: (grabbed.append((rect.width, rect.height, mask)), np.full((rect.height, rect.width, 3), (235, 235, 235), np.uint8))[1],
    )
    eng._shop_loop_step(window.Rect(0, 0, 1920, 1080), now=10.0, last_inv_scan=10.0)
    assert eng.snapshot()["shop"] is None
    assert len(grabbed) == 1 and grabbed[0][0] < 900 and grabbed[0][1] < 100 and grabbed[0][2] is False

    # 2) overlay_pin_button=True 时，即使 overlay_on_demand=True 也会常驻显示小浮球
    eng._set(phase="ingame")
    eng.settings.overlay_on_demand = True
    eng.settings.overlay_pin_button = False
    eng.settings.overlay_pin_panel = False
    panel = ControlPanel(eng)
    try:
        panel._pin_over = True
        assert panel.button_needed(eng.snapshot(), window.Rect(0, 0, 1920, 1080), True) is False
        eng.settings.overlay_pin_button = True
        assert panel.button_needed(eng.snapshot(), window.Rect(0, 0, 1920, 1080), True) is True
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()

    # 3) 方向 B1 本机 Token 发送 Bearer 头且不出现在 snapshot() 明文中
    eng.settings.teammate_api_url = "http://127.0.0.1:9999/api?riot_id={riot_id}"
    eng.settings.teammate_api_token = "secret-local-token-xyz"
    snap = eng.snapshot()
    assert snap["settings"]["teammate_api_configured"] is True
    assert "secret-local-token-xyz" not in str(snap)

    seen_headers = {}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"games": 15, "win_rate": 0.6, "kda": 4.1, "top_heroes": ["阿狸"]}

    def fake_get(url, headers=None, timeout=4.0):
        seen_headers.update(headers or {})
        return _FakeResp()

    monkeypatch.setattr(teammate_profile.requests, "get", fake_get)
    got = teammate_profile.fetch_external_summary("测试#1234", eng.settings.teammate_api_url, token=eng.settings.teammate_api_token)
    assert got is not None and got["win_rate"] == 0.6
    assert seen_headers.get("Authorization") == "Bearer secret-local-token-xyz"
    eng.stop()


def test_scoreboard_tracker_fed_ad_and_ap_dynamic_threat_rules(tmp_path):
    from lolhex.vision import scoreboard as sb_mod

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")  # 阿狸
    eng._ensure_item_bank()
    eng._ensure_hero_bank()
    bundled_h = portraits.hero_icons()
    raw_items = bundled_icons().get("item") or {}

    ally_ids = ["103", "11", "67", "555", "254"]
    # 敌方只有 1 名物理（李青 64）+ 2 名法师（拉克丝 99、布兰德 63）+ 2 名辅助/坦克（锤石 412、阿利斯塔 12）
    # 静态定位原本不会触发高物伤规则，但当李青 11/2/5 杀穿时应立刻触发物理核心发育护甲/中娅建议！
    enemy_ids = ["64", "99", "63", "412", "12"]

    frame1 = np.full((1080, 1920, 3), (120, 120, 120), np.uint8)
    hx0, hy0, hx1, hy1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.header_box, 1920, 1080, anchor="center")
    frame1[hy0:hy1, hx0:hx1] = (43, 33, 14)
    for hid, box in zip(ally_ids, sb_mod.DEFAULT_LAYOUT.ally_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame1, icon, box, anchor="center")
    # 第 1 帧只露出前 3 名敌人（模拟战争迷雾），给李青放幽梦之灵(3142)
    for idx, hid in enumerate(enemy_ids[:3]):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame1, icon, sb_mod.DEFAULT_LAYOUT.enemy_portraits[idx], anchor="center")
    ad_item = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items["3142"]), np.uint8), cv2.IMREAD_COLOR)
    _paste_resolved(frame1, ad_item, sb_mod.DEFAULT_LAYOUT.enemy_items[0][0], anchor="center")

    kda_f1 = iter(["11/2/5", "2/4/3", "1/5/2", "", ""])
    snap1 = eng.scan_scoreboard(frame1, kda_reader=lambda _c: (next(kda_f1, ""), 0.99))
    assert snap1 is not None and snap1["source"] == "scoreboard_ocr"
    assert snap1["enemy_ids"] == ["64", "99", "63"]
    assert snap1["enemies"][0]["fed"] is True and "3142" in snap1["enemies"][0]["items"]

    # 自动联动动态物理核心威胁规则（含非统计声明）
    rec1 = eng.shop_recommendations("103")
    assert rec1 and any(r["rule_id"] == "enemy_fed_ad" and r["source"] == "rule" and "非统计" in r["disclaimer"] for r in rec1["rule_adjustments"])
    assert any("李青(11/2/5)" in r["rule_reason"] for r in rec1["rule_adjustments"])

    # 第 2 帧：后 2 名敌人现身，但第 0 行模拟战争迷雾空着 → 跨帧增量合并保留已确认的李青和 KDA！
    frame2 = np.full((1080, 1920, 3), (120, 120, 120), np.uint8)
    frame2[hy0:hy1, hx0:hx1] = (43, 33, 14)
    for hid, box in zip(ally_ids, sb_mod.DEFAULT_LAYOUT.ally_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame2, icon, box, anchor="center")
    for idx in (3, 4):
        hid = enemy_ids[idx]
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame2, icon, sb_mod.DEFAULT_LAYOUT.enemy_portraits[idx], anchor="center")
    kda_f2 = iter(["", "10/1/8", "1/5/2", "0/3/9", "1/4/7"])
    snap2 = eng.scan_scoreboard(frame2, kda_reader=lambda _c: (next(kda_f2, ""), 0.99))
    assert snap2 is not None and set(snap2["enemy_ids"]) == set(enemy_ids)
    # 李青仍在，同时拉克丝 10/1/8 也触发法系核心威胁！
    rec2 = eng.shop_recommendations("103")
    rule_ids2 = {r["rule_id"] for r in rec2["rule_adjustments"]}
    assert "enemy_fed_ad" in rule_ids2 and "enemy_fed_ap" in rule_ids2


def test_shop_recommended_tab_3_big_cards_and_9_popular_slots(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    bank = eng._ensure_item_bank()
    raw_items = bundled_icons().get("item") or {}
    rec_ids = ["3158", "6653", "3020"]
    pop_ids = ["3020", "4645", "6655", "3089", "6653", "3100", "3135", "4646", "3157"]

    frame = np.full((1080, 1920, 3), (28, 22, 18), np.uint8)
    for iid, box in zip(rec_ids, shop.DEFAULT_LAYOUT.recommended_boxes):
        icon = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box, anchor="center")
    for iid, box in zip(pop_ids, shop.DEFAULT_LAYOUT.popular_boxes):
        icon = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items[iid]), np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box, anchor="center")

    res = shop.read_shop(frame, bank, (0, 0), anchor_reader=None)
    assert res["open"] is True
    assert len(res["slots"]) == 12
    assert set(s["item_id"] for s in res["slots"]) == set(rec_ids + pop_ids)


def test_team_comp_analysis_and_champ_select_bench_fill(tmp_path):
    from lolhex import team_comp
    from lolhex.ui.overlay import champ_select_summary

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)

    # 1) 全 AD 阵容（薇恩 67、凯特琳 51、劫 238、亚索 157）+ 备选池有法师（拉克丝 99、阿狸 103）
    comp_ad = team_comp.analyze_team_comp(eng.store, ["67", "51", "238", "157"], ["99", "103", "516"], brief_fn=eng.hero_brief)
    assert comp_ad is not None
    assert any(i["code"] == "all_ad" for i in comp_ad["issues"])
    assert any(p["hero_id"] in ("99", "103") and "补法伤" in p["reason"] for p in comp_ad["bench_picks"])
    assert "偏全 AD" in comp_ad["summary"]

    # 2) 全 AP 阵容（拉克丝 99、阿狸 103、布兰德 63、维克托 112）+ 备选池有射手/坦克（凯特琳 51、奥恩 516）
    comp_ap = team_comp.analyze_team_comp(eng.store, ["99", "103", "63", "112"], ["51", "516"], brief_fn=eng.hero_brief)
    assert comp_ap is not None
    codes = {i["code"] for i in comp_ap["issues"]}
    assert "all_ap" in codes and "no_frontline" in codes
    reasons = {p["hero_id"]: p["reason"] for p in comp_ap["bench_picks"]}
    assert "补物伤" in reasons.get("51", "") and "补前排" in reasons.get("516", "")

    # 3) 偏全肉缺输出（奥恩 516、蒙多 36、塔姆 223、波比 78）+ 备选池有射手（凯特琳 51）
    comp_tank = team_comp.analyze_team_comp(eng.store, ["516", "36", "223", "78"], ["51"], brief_fn=eng.hero_brief)
    assert comp_tank is not None
    assert any(i["code"] == "all_tank" for i in comp_tank["issues"])
    assert any(p["hero_id"] == "51" and "补输出" in p["reason"] for p in comp_tank["bench_picks"])

    # 4) 验证 champ_select_summary 自动渲染阵容短板提示
    html = champ_select_summary({
        "team": [{"hero_id": "67", "name": "薇恩", "win": 0.51, "grade": "B"}],
        "bench": [{"hero_id": "99", "name": "拉克丝", "win": 0.53, "grade": "A"}],
        "mine": "67",
        "team_comp": comp_ad,
    })
    assert "偏全 AD" in html and "备选建议" in html
    eng.stop()


def test_shop_anti_flicker_nav_hint_and_control_panel_pin_and_enemies(tmp_path, monkeypatch):
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui import overlay
    from lolhex.ui.overlay import ControlPanel

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")  # 阿狸 (#1 首件 黯炎火炬 -> 法师分类)

    # 1) 2 帧防闪烁滞回：同一视图下格子临时丢失 2 帧保持稳定，第 3 帧或切页才移除
    cache = shop.ShopViewCache(hold_misses=2)
    ctx = (1920, 1080, (0, 0), "recommended", None)
    s1 = {"slot": 0, "item_id": "2503", "score": 0.9, "box": (400, 700, 440, 740)}
    s2 = {"slot": 1, "item_id": "4645", "score": 0.9, "box": (470, 700, 510, 740)}
    assert len(cache.stabilize_slots(ctx, [s1, s2])) == 2
    assert len(cache.stabilize_slots(ctx, [s1])) == 2  # miss 1: kept
    assert len(cache.stabilize_slots(ctx, [s1])) == 2  # miss 2: kept
    assert len(cache.stabilize_slots(ctx, [s1])) == 1  # miss 3: dropped

    # 2) 属性反推商店分类
    assert shop.infer_item_category(["SpellDamage", "Mana"]) == "mage"
    assert shop.infer_item_category(["Damage", "CriticalStrike", "AttackSpeed"]) == "marksman"
    assert shop.infer_item_category(["ArmorPenetration", "Damage"]) == "assassin"
    assert shop.infer_item_category(["Armor", "Health"]) == "tank"

    # 3) ControlPanel 固定展开面板不自动收起 + 浮窗内直接预设敌方阵容
    eng._set(phase="ingame")
    eng.settings.overlay_pin_panel = True
    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        panel.show()
        panel.update_from(eng.snapshot())
        # 即使模拟离开鼠标很久，开启「📌 固定面板」后也不会自动收起
        panel._away_since = 0.0
        panel.auto_hide("ingame", False)
        assert panel.expanded is True

        # 浮窗内一键切换「多法伤」敌方预设，无需切回桌面 APP
        panel._apply_enemy_preset(["99", "63", "134", "1", "51"])
        snap = eng.snapshot()
        assert snap["enemies"] and snap["enemies"]["profile"]["ap_count"] >= 3
        assert "敌方(5)" in panel.enemy_summary_label.text()
        assert "阵容提示（规则·非统计）" in panel.info.text()
        # 点击清空
        panel._clear_enemies()
        assert eng.snapshot()["enemies"] is None
    finally:
        panel.close()
        panel.deleteLater()
        eng.stop()
        app.processEvents()


def test_default_pinned_overlay_policy_and_config_migration(tmp_path):
    """新策略：浮窗面板与小圆球默认固定；老版本未手改的 config 自动迁移为固定，用户手关则保留。"""
    import json

    s_default = Settings()
    assert s_default.overlay_pin_panel is True
    assert s_default.overlay_pin_button is True

    # 老配置（user_set 中没有手改过 pin）→ 自动升级为 True
    old_cfg = tmp_path / "old_config.json"
    old_cfg.write_text(
        json.dumps({"overlay_pin_panel": False, "overlay_pin_button": False, "user_set": ["badge_position"]}),
        encoding="utf-8",
    )
    migrated = Settings.load(old_cfg)
    assert migrated.overlay_pin_panel is True
    assert migrated.overlay_pin_button is True

    # 用户明确手动取消固定（在 user_set 中）→ 尊重用户选择保持 False
    user_cfg = tmp_path / "user_config.json"
    user_cfg.write_text(
        json.dumps({
            "overlay_pin_panel": False,
            "overlay_pin_button": False,
            "user_set": ["overlay_pin_panel", "overlay_pin_button"],
        }),
        encoding="utf-8",
    )
    kept = Settings.load(user_cfg)
    assert kept.overlay_pin_panel is False
    assert kept.overlay_pin_button is False


def test_champ_select_too_many_marksmen_mages_and_banner_paint(tmp_path):
    """选人界面检测全射手/射手过多、全法师/法师过多、均衡构成，并在选人悬浮层直接绘制阵容诊断横幅。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QImage
    from lolhex import team_comp
    from lolhex.ui.overlay import ChampSelectLayer, champ_select_summary

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)

    # 1) 3 射手 + 1 法师（有法伤，不触发 all_ad，但必须触发射手过多 + 缺前排，推荐备选池前排奥恩 516）
    comp_adc = team_comp.analyze_team_comp(eng.store, ["51", "67", "222", "99"], ["516", "103"], brief_fn=eng.hero_brief)
    assert comp_adc is not None
    codes_adc = {i["code"] for i in comp_adc["issues"]}
    assert "too_many_marksmen" in codes_adc and "no_frontline" in codes_adc
    assert any(p["hero_id"] == "516" and "补前排" in p["reason"] for p in comp_adc["bench_picks"])
    assert "射手过多" in comp_adc["banner_text"]

    # 2) 3 法师 + 1 战士（有物伤，不触发 all_ap，但必须触发法师过多）
    comp_mage = team_comp.analyze_team_comp(eng.store, ["99", "103", "63", "157"], ["516", "51"], brief_fn=eng.hero_brief)
    assert comp_mage is not None
    assert any(i["code"] == "too_many_mages" for i in comp_mage["issues"])
    assert "法师过多" in comp_mage["banner_text"]

    # 3) 均衡阵容（坦克 + 战士 + 射手 + 法师）→ balanced=True，仍有清晰构成横幅
    comp_ok = team_comp.analyze_team_comp(eng.store, ["516", "157", "51", "99"], ["103"], brief_fn=eng.hero_brief)
    assert comp_ok is not None and comp_ok["balanced"] is True
    assert comp_ok["summary"] == ""
    assert "阵容较均衡" in comp_ok["banner_text"]
    assert "阵容较均衡" in champ_select_summary({"team": [], "bench": [], "team_comp": comp_ok})

    # 4) ChampSelectLayer 在选人画面直接渲染阵容诊断横幅
    layer = ChampSelectLayer()
    try:
        layer.resize(1280, 720)
        layer.cs = {
            "team": [{"hero_id": "51", "win": 0.52, "grade": "A", "rank": 20, "total": 173, "box": (60, 110, 115, 165)}],
            "bench": [{"hero_id": "516", "win": 0.53, "grade": "S", "box": (360, 12, 408, 60)}],
            "mine": "51",
            "team_comp": comp_adc,
        }
        img = QImage(1280, 720, QImage.Format_ARGB32)
        img.fill(0)
        layer.render(img)
    finally:
        from lolhex.vision import window
        layer.cs = None
        layer.close()
        layer.deleteLater()
        eng.stop()
        app.processEvents()
        with window._drawn_lock:
            window._drawn.pop("ChampSelectLayer", None)


def test_bilateral_live_scoreboard_kda_and_overlay_display(tmp_path):
    """局内 Tab 记分板实时识别双方英雄+装备+双方 KDA，并同步展示我方/敌方双边实时阵容与对局建议。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from lolhex.ui.overlay import ControlPanel
    from lolhex.vision import scoreboard as sb_mod

    app = PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    eng._ensure_item_bank()
    eng._ensure_hero_bank()
    bundled_h = portraits.hero_icons()
    raw_items = bundled_icons().get("item") or {}

    ally_ids = ["103", "67", "51", "222", "157"]
    enemy_ids = ["516", "36", "99", "63", "112"]

    frame = np.full((1080, 1920, 3), (120, 120, 120), np.uint8)
    hx0, hy0, hx1, hy1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.header_box, 1920, 1080, anchor="center")
    frame[hy0:hy1, hx0:hx1] = (43, 33, 14)
    for hid, box in zip(ally_ids, sb_mod.DEFAULT_LAYOUT.ally_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box, anchor="center")
    for hid, box in zip(enemy_ids, sb_mod.DEFAULT_LAYOUT.enemy_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box, anchor="center")
    # 双方各放 1 件装备便于验证
    item_png = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items["3089"]), np.uint8), cv2.IMREAD_COLOR)
    _paste_resolved(frame, item_png, sb_mod.DEFAULT_LAYOUT.enemy_items[2][0], anchor="center")
    _paste_resolved(frame, item_png, sb_mod.DEFAULT_LAYOUT.ally_items[0][0], anchor="center")

    # 前 5 个给敌方，后 5 个给我方（双方 KDA 同时读取）
    kdas = iter(["2/4/5", "8/1/12", "3/3/6", "1/5/4", "2/4/7", "10/1/8", "3/4/5", "2/3/6", "1/4/5", "4/3/6"])
    snap_sb = eng.scan_scoreboard(frame, kda_reader=lambda _c: (next(kdas, ""), 0.99))
    assert snap_sb is not None
    assert snap_sb["allies"][0]["kda"] == [10, 1, 8] and snap_sb["allies"][0]["fed"] is True
    assert snap_sb["enemies"][1]["kda"] == [8, 1, 12] and snap_sb["enemies"][1]["fed"] is True

    st = eng.snapshot()
    assert set(st["allies"]) == set(ally_ids)
    opening = (st.get("enemies") or {}).get("opening_analysis") or {}
    assert opening.get("live_updated") is True
    assert opening.get("ally_advantage") and opening["ally_advantage"][0]["hero_id"] == "103"
    assert opening.get("enemy_advantage") and opening["enemy_advantage"][0]["hero_id"] == "36"

    # ControlPanel 局内精简：只显示敌方阵容 + Tab实时（test.32 起去掉已知的「我方(5)」行并隐藏局内手动搜英雄框）
    eng._set(phase="ingame")
    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        panel.update_from(eng.snapshot())
        bar_txt = panel.enemy_summary_label.text()
        assert "我方(5)" not in bar_txt
        assert "敌方(5)" in bar_txt
        assert "Tab实时" in bar_txt
        assert "双边分析（规则·非统计）" not in bar_txt
        assert panel.search_box.isHidden()
    finally:
        panel.close()
        panel.deleteLater()
        eng.stop()
        app.processEvents()
