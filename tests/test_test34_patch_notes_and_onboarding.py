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


SAMPLE_2624_LINES = [
    "海克斯大乱斗",
    "关于削弱，团队将针对伤害超模者们进行调整。【终极九头蛇】的伤害太高了，必须削弱一下。调整了【大腕】，将部分百分比额外攻击力转为固定攻击力。团队也注意到【泰坦的坚决】让一些英雄过于强大，因此会稍微回调之前的增强。",
    "关于增强，【远射天资】和【升级：焚天】将获得一些增强。团队也全面更新了【电涌力场】。",
    "强化符文",
    "远射天资",
    "最大射程额外附带伤害：15%额外攻击力 + 20%法术强度 → 22%额外攻击力 + 20%法术强度",
    "黄铜爆音",
    "伤害：120 - 140 (+70%额外攻击力) (+50%法术强度) 到 200 - 600 (+115%额外攻击力) (+80%法术强度) → 90 - 160 (+80%额外攻击力) (+60%法术强度) 到 200 - 700 (+125%额外攻击力) (+90%法术强度)",
    "升级：焚天",
    "已损失生命值治疗：9% → 15%",
    "终极九头蛇",
    "主动伤害：对目标造成6%最大生命值的额外物理伤害，对其他敌人造成10%最大生命值的额外物理伤害 → 对目标造成4%最大生命值的额外物理伤害，对其他敌人造成7%最大生命值的额外物理伤害",
    "被动伤害：80%攻击力+2%最大生命值物理伤害 → 60%攻击力+2%最大生命值物理伤害",
    "泰坦的坚决",
    "每级【战神附体】层数7 → 8",
    "大腕",
    "攻击力加成：25%额外攻击力 → 10%额外攻击力 + 40额外攻击力",
    "单曲红人",
    "新增 效果：除了技能急速外，还会转化槽位技能急速",
    "BUG修复",
]


def test_parse_2624_colon_augment_and_direction_and_clean_summary():
    from lolhex.data import patch_notes, store

    static = store.bundled_static()
    doc = patch_notes.parse_aram_hex_patch_notes(
        "26.24版本更新公告",
        "2026-12-09 18:09:15",
        SAMPLE_2624_LINES,
        static["heroes"],
        static["augments"],
        doc_id="37104441",
    )
    assert doc is not None and doc["patch"] == "26.24"
    # 1. 含中文冒号的「升级：焚天」必须独立拆出，不得吞进「黄铜爆音」
    assert "2143" in doc["augments"], "升级：焚天(2143) 必须被独立解析"
    assert doc["augments"]["2143"]["direction"] == "buff"
    assert "9%⇒15%" in doc["augments"]["2143"]["short"]
    assert "治疗" not in doc["augments"]["3071"]["short"]
    # 2. 黄铜爆音摘要不得留残缺左括号
    assert "(" not in doc["augments"]["3071"]["short"]
    assert "120-140⇒90-160" in doc["augments"]["3071"]["short"]
    # 3. 泰坦的坚决（每级层数 7⇒8）必须判为削弱
    assert doc["augments"]["1001"]["direction"] == "nerf"
    assert doc["augments"]["1001"]["badge"] == "26.24 削弱"
    # 4. 终极九头蛇优先取精炼数值行
    assert doc["augments"]["2141"]["direction"] == "nerf"
    assert "80%攻击力⇒60%攻击力" in doc["augments"]["2141"]["short"]
    # 5. 大腕按导语与混合数值归为调整
    assert doc["augments"]["3018"]["direction"] == "adjust"


def test_patch_changes_flow_into_recommend_panel_overlay_and_cards(tmp_path, monkeypatch):
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from lolhex import panel, recommend
    from lolhex.config import Settings
    from lolhex.data import patch_notes
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine
    from lolhex.ui.overlay import BadgeLayer, ControlPanel
    from lolhex.vision import window as win

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    store = PublicStore(tmp_path, check_updates=False)

    # 1. 内置快照默认已加载最新 26.24（含升级：焚天 2143 增强、泰坦的坚决 1001 削弱、终极九头蛇 2141 削弱）
    assert store.augment_patch_note("2143") is not None
    assert store.augment_patch_note("2143")["direction"] == "buff"
    assert store.augment_patch_note("1001") is not None
    assert store.augment_patch_note("1001")["direction"] == "nerf"
    assert store.augment_patch_note("2141")["direction"] == "nerf"
    assert store.patch_notes_meta()["stats_lag"] is True

    # 2. recommend.evaluate 附加 patch_change 且不破坏原有推荐结构
    ev = recommend.evaluate(store, "777", ["2141", "2143", "1001"])
    by_id = {r["augment_id"]: r for r in ev["slots"]}
    assert by_id["2141"]["patch_change"]["badge"] == "26.24 削弱"
    assert by_id["2143"]["patch_change"]["badge"] == "26.24 增强"
    assert by_id["1001"]["patch_change"]["badge"] == "26.24 削弱"

    # 3. BadgeLayer 三选一渲染含 patch_change 的卡片，且单行提醒精简不撑爆宽度
    layer = BadgeLayer()
    game = win.Rect(0, 0, 1920, 1080)
    boxes = [[440, 420, 750, 470], [810, 420, 1120, 470], [1180, 420, 1490, 470]]
    snap_offer = {"settings": {"badge_position": "top"}, "offer": {"boxes": boxes, "padded": True}, "evaluation": ev}
    layout = layer._badge_layout(snap_offer)
    patch_lines = [ln for row in layout for ln in row[3] if "26.24" in ln]
    assert len(patch_lines) == 3
    assert all(len(ln) <= 36 for ln in patch_lines), f"三选一提醒行过长：{patch_lines}"
    assert all("数据延迟" in ln for ln in patch_lines)
    layer.update_from(snap_offer, game, 0)
    img = QImage(1920, 1080, QImage.Format_ARGB32)
    img.fill(0)
    layer.render(img)
    layer.close()

    # 4. 切入含英雄海斗修正的 26.23 公告文档，验证 hero_panel 与 ControlPanel 局内悬浮窗对永恩(777)生效、对安妮(1)不显示
    doc_hero = patch_notes.parse_aram_hex_patch_notes(
        "26.23版本更新公告",
        "2026-11-18 18:51:30",
        SAMPLE_PATCH_LINES,
        store.heroes,
        store.augments,
    )
    store.patch_notes.set_document(doc_hero, persist=False)
    p = panel.hero_panel(store, "777", allow_network=False)
    assert p is not None and p["hero_patch_note"]["badge"] == "26.23 削弱"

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
