"""test.34 回归测试：海克斯大乱斗版本公告改动提醒与首次安装 6 步使用教程。"""

from __future__ import annotations

from types import SimpleNamespace


SAMPLE_PATCH_LINES = [
    "英雄",
    "黑暗之女 安妮",
    "R - 提伯斯之怒",
    "提伯斯生命值：1150 - 3500 ⇒ 1275 - 4000",
    "海克斯大乱斗",
    "英雄",
    "布兰德",
    "承受伤害：110% ⇒ 105%",
    "永恩",
    "承受伤害：97% ⇒ 100%",
    "造成伤害：105% ⇒ 100%",
    "拉克丝",
    "护盾修正：80% ⇒ 100%",
    "强化符文",
    "新增 坚不可破",
    "获得20护甲，然后额外护甲提高25%。",
    "弹跳蜜蜂",
    "基础攻击力百分比：50 - 100% ⇒ 60%",
    "拯救",
    "冷却时间：90秒 ⇒ 50秒",
    "赛季之星",
    "新增 彼岸灵花",
]

SAMPLE_TFT_LINES = [
    "亲爱的召唤师：",
    "团队已于12月8日12:00左右进行了不停机更新，以进行一些《云顶之弈》的平衡性调整和BUG修复。",
    "· 【阿狸】狐火伤害：28/42法术加成 → 27/40法术加成",
]


def test_parse_aram_hex_only_and_filter_tft():
    from lolhex.data import patch_notes, store

    static = store.bundled_static()
    heroes = static["heroes"]
    augments = static["augments"]

    # 1. 云顶之弈不停机热修必须被严格过滤
    assert patch_notes.is_tft_announcement("2026年12月8日 不停机更新公告", SAMPLE_TFT_LINES) is True
    assert patch_notes.parse_aram_hex_patch_notes("2026年12月8日 不停机更新公告", "2026-12-08 11:54:30", SAMPLE_TFT_LINES, heroes, augments) is None

    # 2. 仅提取「海克斯大乱斗」专属改动，不包含峡谷全局安妮(1)改动
    doc = patch_notes.parse_aram_hex_patch_notes(
        "26.23版本更新公告",
        "2026-11-18 18:51:30",
        SAMPLE_PATCH_LINES,
        heroes,
        augments,
        doc_id="37102797",
    )
    assert doc is not None
    assert doc["patch"] == "26.23"
    assert "1" not in doc["heroes"], "不得混入召唤师峡谷全局英雄（安妮）"

    # 海斗英雄方向判定精准
    assert doc["heroes"]["63"]["direction"] == "buff"      # 布兰德 承受伤害 110%⇒105% = 增强
    assert doc["heroes"]["777"]["direction"] == "nerf"     # 永恩 承伤↑ + 造伤↓ = 削弱
    assert doc["heroes"]["99"]["direction"] == "buff"      # 拉克丝 护盾修正 80%⇒100% = 增强

    # 海斗强化符文方向判定精准
    assert doc["augments"]["3048"]["direction"] == "nerf"  # 弹跳蜜蜂 削弱
    assert doc["augments"]["3039"]["direction"] == "buff"  # 拯救 冷却 90⇒50 = 增强
    assert doc["augments"]["3265"]["direction"] == "new"   # 坚不可破 新增


def test_stats_lag_detection_handles_patch_version_and_window():
    from lolhex.data import patch_notes

    # 26.23 ↔ 数据集 16.23 且统计窗在 11-24 ~ 12-01（晚于 11-18 公告） → 无滞后
    doc_same = {"patch": "26.23", "published_at": "2026-11-18 18:51:30"}
    st_caught_up = {
        "dataset_patch": "16.23",
        "dataset_window": {"start": "2026-11-24T17:00:00+08:00", "end_exclusive": "2026-12-01T18:00:00+08:00"},
    }
    lag, _ = patch_notes.compute_stats_lag(doc_same, st_caught_up)
    assert lag is False

    # 官方发了 26.24，但统计数据还在 16.23 → 标明数据滞后
    doc_newer = {"patch": "26.24", "published_at": "2026-12-03 18:00:00"}
    lag2, reason2 = patch_notes.compute_stats_lag(doc_newer, st_caught_up)
    assert lag2 is True and "26.24" in reason2 and "16.23" in reason2

    # 统计窗跨越公告发布日（新旧版本混采） → 标明数据滞后
    doc_overlap = {"patch": "26.23", "published_at": "2026-11-27 12:00:00"}
    lag3, reason3 = patch_notes.compute_stats_lag(doc_overlap, st_caught_up)
    assert lag3 is True and "26.23" in reason3


def test_patch_changes_flow_into_recommend_panel_overlay_and_cards(tmp_path, monkeypatch):
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from lolhex import panel, recommend
    from lolhex.config import Settings
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine
    from lolhex.ui.overlay import BadgeLayer, ControlPanel
    from lolhex.vision import window as win

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    store = PublicStore(tmp_path, check_updates=False)

    # 1. 内置快照默认已加载 26.23 永恩(777)与弹跳蜜蜂(3048)/拯救(3039)
    assert store.hero_patch_note("777") is not None
    assert store.hero_patch_note("777")["direction"] == "nerf"
    assert store.augment_patch_note("3048") is not None
    assert store.augment_patch_note("3048")["direction"] == "nerf"
    assert store.augment_patch_note("3039")["direction"] == "buff"

    # 2. recommend.evaluate 附加 patch_change 且不破坏原有推荐结构
    ev = recommend.evaluate(store, "777", ["3048", "3039", "1001"])
    by_id = {r["augment_id"]: r for r in ev["slots"]}
    assert by_id["3048"]["patch_change"]["badge"] == "26.23 削弱"
    assert by_id["3039"]["patch_change"]["badge"] == "26.23 增强"
    assert "patch_change" not in by_id["1001"]

    # 3. hero_panel 透传 hero_patch_note 与各海克斯 patch_change
    p = panel.hero_panel(store, "777", allow_network=False)
    assert p is not None and p["hero_patch_note"]["badge"] == "26.23 削弱"

    # 4. BadgeLayer 三选一渲染含 patch_change 的卡片无异常且包含提醒行
    layer = BadgeLayer()
    game = win.Rect(0, 0, 1920, 1080)
    boxes = [[440, 420, 750, 470], [810, 420, 1120, 470], [1180, 420, 1490, 470]]
    snap_offer = {"settings": {"badge_position": "top"}, "offer": {"boxes": boxes, "padded": True}, "evaluation": ev}
    layout = layer._badge_layout(snap_offer)
    all_lines = [ln for row in layout for ln in row[3]]
    assert any("26.23 削弱" in ln for ln in all_lines)
    assert any("26.23 增强" in ln for ln in all_lines)
    layer.update_from(snap_offer, game, 0)
    img = QImage(1920, 1080, QImage.Format_ARGB32)
    img.fill(0)
    layer.render(img)
    layer.close()

    # 5. ControlPanel 局内悬浮窗对永恩(777)展示海斗削弱提醒；对无改动英雄(1 安妮)不展示
    eng = Engine(Settings(check_data_updates=False), home=tmp_path, store=store)
    cp = ControlPanel(eng)
    eng.set_hero("777")
    eng._set(phase="ingame")
    cp.update_from(eng.snapshot())
    assert "26.23 削弱海斗修正" in cp.info.text()

    eng.set_hero("1")
    cp.update_from(eng.snapshot())
    assert "海斗修正" not in cp.info.text()
    cp.close()
    app.processEvents()


def test_onboarding_tour_walks_all_pages_clears_highlights_and_persists_seen_welcome(store, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow
    from lolhex.ui.onboarding import TOUR_STEPS

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    cfg = tmp_path / "config.json"
    settings = Settings.load(cfg)
    assert settings.seen_welcome is False

    eng = Engine(settings, home=tmp_path, store=store)
    overlay_stub = SimpleNamespace(
        set_visible=lambda *a: None,
        panel=SimpleNamespace(corner="top-right", set_pinned_panel=lambda *a: None, set_pinned_ball=lambda *a: None),
        refresh=lambda *a: None,
    )
    w = MainWindow(eng, overlay_stub)
    assert hasattr(w, "btn_tour") and w.btn_tour.text() == "使用教程"

    # 对局中触发首次引导应自动推迟，不抢焦点
    eng._set(phase="ingame")
    w.start_onboarding_tour(defer_if_busy=True)
    assert w._tour_dialog is None
    assert w._deferred_tour is True

    # 回到游戏外启动教程并走完 6 步
    eng._set(phase=None)
    w.start_onboarding_tour(defer_if_busy=True)
    dlg = w._tour_dialog
    assert dlg is not None and dlg.current_step == 0

    visited_tabs: list[int] = []
    for step_idx in range(len(TOUR_STEPS) - 1):
        dlg.next_step()
        app.processEvents()
        assert dlg.current_step == step_idx + 1
        visited_tabs.append(w.tabs.currentIndex())

    # 依次走过 出装(0) → 排行(3) → 海克斯(1) → 局内(0) → 设置(2)
    assert visited_tabs == [0, 3, 1, 0, 2]

    # 最后一步点击「完成并开始使用」
    dlg.next_step()
    app.processEvents()
    assert w._tour_dialog is None
    assert settings.seen_welcome is True
    assert Settings.load(cfg).seen_welcome is True
    # 所有导航按钮高亮已完全清理
    assert all(not btn.property("tourHighlight") for btn in w._nav_buttons)
    w.close()
    app.processEvents()
