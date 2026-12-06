"""test.20 专项回归测试：
1. Tab 记分板与加载页敌我判反修复（my_hero_id / known_ally_ids / 红蓝比分色）；
2. 海克斯联动（如 1152 钢化你心 → 3084 心之钢）优先改写 next_recommended_id；
3. AD 多 / AP 多防装池校准；
4. 局内悬浮窗精简（隐藏队友栏、召唤师技能、推荐海克斯、冗长双边分析 + 去大灰框 + 透明度可调）；
5. 悬浮窗「跳过」与「恢复」装备 + 本地脱敏事件缓冲；
6. 布隆浮球拖拽手势、自定义位置持久化与复位。
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from lolhex.config import Settings
from lolhex.data.public import expand_owned_items, wilson_lower_bound
from lolhex.engine import Engine
from lolhex.item_rules import load_item_knowledge
from lolhex.vision import loading, portraits, scoreboard as sb_mod, shop, window as win


def _paste_resolved(canvas, icon, box, anchor="center"):
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = shop.resolve_box(box, w, h, anchor=anchor)
    resized = cv2.resize(icon, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    canvas[y0:y1, x0:x1] = resized


def test_scoreboard_auto_swaps_when_ally_on_right(tmp_path):
    """红蓝方互换（我方在 Tab 记分板右侧）时，通过己方英雄 / 红蓝比分色自动纠正敌我归属。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng._ensure_hero_bank()
    bundled_h = portraits.hero_icons()

    enemy_ids = ["63", "61", "120", "62", "1"]      # 左侧敌方（火男、发条、人马、猴子、安妮）
    ally_ids = ["81", "412", "30", "11", "48"]      # 右侧我方（EZ、锤石、死歌、剑圣、巨魔）

    frame = np.full((1080, 1920, 3), (120, 120, 120), np.uint8)
    hx0, hy0, hx1, hy1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.header_box, 1920, 1080, anchor="center")
    frame[hy0:hy1, hx0:hx1] = (43, 33, 14)
    # 顶栏左侧画红字比分（敌方），右侧画蓝字比分（我方）
    lx0, ly0, lx1, ly1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.left_score_box, 1920, 1080, anchor="center")
    rx0, ry0, rx1, ry1 = shop.resolve_box(sb_mod.DEFAULT_LAYOUT.right_score_box, 1920, 1080, anchor="center")
    frame[ly0:ly1, lx0:lx1] = (20, 20, 210)
    frame[ry0:ry1, rx0:rx1] = (210, 130, 20)

    for hid, box in zip(enemy_ids, sb_mod.DEFAULT_LAYOUT.ally_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box)
    for hid, box in zip(ally_ids, sb_mod.DEFAULT_LAYOUT.enemy_portraits):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box)

    # 1) 仅靠红蓝比分色自动判别我方在右列（剑圣 11 必须在 allies、绝不能在 enemies）
    res_color = sb_mod.read_scoreboard(frame, eng._ensure_hero_bank())
    assert res_color["open"] is True
    assert res_color["ally_side"] == "right"
    assert "11" in res_color["ally_ids"] and "11" not in res_color["enemy_ids"]
    assert "63" in res_color["enemy_ids"]

    # 2) 去掉比分颜色后，仅靠 my_hero_id="48"（巨魔）同样能判别我方在右列
    frame[ly0:ly1, lx0:lx1] = (43, 33, 14)
    frame[ry0:ry1, rx0:rx1] = (43, 33, 14)
    res_hero = sb_mod.read_scoreboard(frame, eng._ensure_hero_bank(), my_hero_id="48")
    assert res_hero["ally_side"] == "right"
    assert "11" in res_hero["ally_ids"] and "48" in res_hero["ally_ids"]
    assert "11" not in res_hero["enemy_ids"]


def test_loading_screen_uses_known_ally_ids_when_gold_missing(tmp_path):
    """加载页金色名字未命中且未传 my_hero_id 时，可用选人阶段已知队友集合判定我方在下排。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    bank = eng._ensure_hero_bank()
    bundled_h = portraits.hero_icons()

    top_ids = ["63", "61", "120", "62", "1"]
    bot_ids = ["81", "412", "30", "11", "48"]
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for hid, box in zip(top_ids, loading.TOP_PORTRAITS):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box)
    for hid, box in zip(bot_ids, loading.BOT_PORTRAITS):
        icon = cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        _paste_resolved(frame, icon, box)

    res = loading.read_loading_screen(frame, bank, known_ally_ids={"11", "48", "81"})
    assert res["self_side"] == "bottom"
    assert {s["hero_id"] for s in res["allies"] if s["hero_id"]} >= {"11", "48"}
    assert "11" not in {s["hero_id"] for s in res["enemies"] if s["hero_id"]}


def test_counter_knowledge_ad_and_ap_tank_pools():
    """AD 多时坦克优先兰顿/反甲/冰心（不再首推无终恨意）；AP 多时优先败魔/振奋铠甲/自然之力。"""
    kb = load_item_knowledge()
    ad_tank = [x["item_id"] for x in kb["counter_scenarios"]["anti_ad_burst_cc"]["items_by_role"]["tank"]]
    ap_tank = [x["item_id"] for x in kb["counter_scenarios"]["anti_ap_burst_poke"]["items_by_role"]["tank"]]
    assert ad_tank[:3] == ["3143", "3075", "3110"]
    assert "2502" not in ad_tank
    assert ap_tank[:3] == ["2504", "3065", "4401"]


def test_augment_synergy_steel_your_heart_and_skip_item(tmp_path):
    """拿到 1152 钢化你心时优先推荐 3084 心之钢；点击跳过后自动顺延并记录脱敏事件。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("48")  # 巨魔
    base_rec = eng.shop_recommendations("48", owned_items=[])
    assert base_rec is not None
    orig_next = base_rec["next_recommended_id"]

    # 1) 拿到「钢化你心」(1152) → next_recommended_id 直接变为 心之钢 (3084)
    eng.set_picked_augments(["1152"])
    syn_rec = eng.shop_recommendations("48", owned_items=[])
    assert syn_rec is not None
    assert syn_rec["next_recommended_id"] == "3084"
    assert syn_rec["augment_synergies"] and syn_rec["augment_synergies"][0]["item_id"] == "3084"

    # 2) 跳过 3084 后，自动顺延到下一件，并记录脱敏反馈事件
    skipped = eng.skip_recommended_item("3084")
    assert "3084" in skipped
    after_skip = eng.shop_recommendations("48", owned_items=[])
    assert after_skip["next_recommended_id"] != "3084"
    assert "3084" in after_skip["skipped_items"]
    assert eng.state["build_feedback_events"] and eng.state["build_feedback_events"][-1]["item_id"] == "3084"

    # 3) 恢复跳过 → 重新回到 3084；切换英雄自动清空 skipped_items
    eng.reset_skipped_items()
    restored = eng.shop_recommendations("48", owned_items=[])
    assert restored["next_recommended_id"] == "3084"

    eng.skip_recommended_item("3084")
    eng.set_hero("103")
    assert eng.state["skipped_items"] == []
    assert orig_next is not None


def test_equiv_items_and_wilson_helper():
    """等价表下沉公共层 + Wilson 下界对小样本收敛正确。"""
    expanded = expand_owned_items(["2530", "3121"])
    assert {"2526", "2530", "3119", "3121"} <= expanded
    assert wilson_lower_bound(554, 1000) > wilson_lower_bound(57, 100)


def test_overlay_ingame_simplification_opacity_and_drag(tmp_path):
    """局内悬浮窗隐藏队友栏/召唤师技能/推荐海克斯、去大灰框、透明度可调、支持浮球拖拽与复位。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from lolhex.ui.overlay import ControlPanel

    PySide6.QApplication.instance() or PySide6.QApplication([])
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("48")
    eng.state["match_teammates"] = [{"raw_name": "测试队友#1234", "tag": "避坑"}]
    eng.set_picked_augments(["1152"])

    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        # 1) 选人阶段（client）保留队友栏
        eng._set(phase="client")
        panel.update_from(eng.snapshot())
        assert not panel.mate_bar.isHidden()

        # 2) 进入局内（ingame）：隐藏队友栏、隐藏召唤师技能、隐藏推荐海克斯、保留跳过链接与海克斯联动
        eng._set(phase="ingame")
        panel.update_from(eng.snapshot())
        assert panel.mate_bar.isHidden()
        info_html = panel.info.text()
        assert "召唤师技能" not in info_html
        assert "推荐海克斯：" not in info_html
        assert "海克斯联动（规则·非统计）" in info_html
        assert panel._current_skip_id == "3084"
        assert not panel.rec_action_bar.isHidden()
        assert not panel.btn_skip_item.isHidden()

        # 3) 外层去大灰框（border:none），保持 PANEL_BG 不变量，透明度滑块可调并持久化
        assert panel.PANEL_BG["standard"] == "#101318ee"
        assert "QWidget#body{background:#101318ee;border:none" in panel.body.styleSheet()
        panel.opacity_slider.setValue(50)
        assert eng.settings.overlay_opacity == 50
        assert "透明 50%" == panel.opacity_label.text()
        assert "rgba(14,18,28,128)" in panel.body.styleSheet()

        # 4) 浮球拖拽：移动 >=5px 进入拖动模式，保存自定义位置，不触发收起，place() 保持拖动位置
        rect = win.Rect(0, 0, 1920, 1080)
        panel.show()
        panel.place(rect, in_client=False)
        start_pos = panel.pos()
        press = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(start_pos.x() + 10, start_pos.y() + 10),
                            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        move = QMouseEvent(QEvent.MouseMove, QPointF(10, 10), QPointF(start_pos.x() - 120, start_pos.y() + 90),
                           Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
        release = QMouseEvent(QEvent.MouseButtonRelease, QPointF(10, 10), QPointF(start_pos.x() - 120, start_pos.y() + 90),
                              Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
        panel.eventFilter(panel.btn, press)
        panel.eventFilter(panel.btn, move)
        panel.eventFilter(panel.btn, release)
        assert panel.expanded is True  # 拖拽未误触收起
        assert len(eng.settings.overlay_custom_pos) == 2
        dragged_pos = panel.pos()
        assert dragged_pos != start_pos
        panel.place(rect, in_client=False)
        assert abs(panel.pos().x() - dragged_pos.x()) <= 2

        # 5) 复位位置回到默认角落
        panel.reset_custom_pos()
        assert eng.settings.overlay_custom_pos == []
    finally:
        panel.close()
