"""test.32 专项测试：破盾巨蛇之牙/四定位重伤、AP 赵信高回血、剑圣/赵信非前排、循环往复不误联动朔极之矛、局内浮窗精简。"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lolhex import item_rules, team_comp
from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.ui.overlay import ControlPanel


def test_generic_haste_augments_never_force_shojin_or_unending_hunger(tmp_path):
    """选了 1068 循环往复 / 1388 / 2091 / 3004 / 1326 等无直接装备绑定海克斯时，绝不误联动朔极之矛(3161)或无穷饥渴(2517)。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("141")  # 凯隐
    eng.set_picked_augments(["2091", "3004", "1326", "1068"])
    rec = eng.shop_recommendations("141", owned_items=[])
    assert rec is not None
    syn_ids = {s["item_id"] for s in rec["augment_synergies"]}
    assert "3161" not in syn_ids
    assert "2517" not in syn_ids
    assert rec["next_recommended_id"] not in ("3161", "2517")
    eng.stop()


def test_master_yi_and_xin_zhao_not_classified_as_frontline():
    """剑圣(11)与赵信(5)属于轻装战士/切入位，在选人阵容补位与局内画像中均不得计为前排。"""
    assert team_comp.is_true_frontline(["fighter", "assassin"], "11") is False
    assert team_comp.is_true_frontline(["fighter", "tank"], "5") is False
    assert team_comp.is_true_frontline(["tank", "fighter"], "516") is True  # 奥恩
    assert team_comp.is_true_frontline(["tank"], "54") is True             # 墨菲特

    class _StubStore:
        heroes = {
            "11": {"id": "11", "name": "易", "roles": ["fighter", "assassin"]},
            "5": {"id": "5", "name": "赵信", "roles": ["fighter", "tank"]},
            "99": {"id": "99", "name": "拉克丝", "roles": ["mage", "support"]},
            "22": {"id": "22", "name": "艾希", "roles": ["marksman", "support"]},
            "103": {"id": "103", "name": "阿狸", "roles": ["mage", "assassin"]},
            "516": {"id": "516", "name": "奥恩", "roles": ["tank", "fighter"]},
        }

    comp = team_comp.analyze_team_comp(_StubStore(), ["11", "5", "99", "22", "103"], bench_ids=["516"])
    assert comp is not None
    assert comp["counts"]["frontline"] == 0
    assert any(it["code"] == "no_frontline" for it in comp["issues"])
    assert any(p["hero_id"] == "516" for p in comp["bench_picks"])


def test_anti_shield_recommends_serpents_fang_for_yasuo_yone_and_global_shield(tmp_path):
    """对面有亚索+璐璐，或开启全局护盾海克斯（如死亡蜡烛护盾）时，物理/战士位稳定推荐 6695 巨蛇之牙。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    # 1) 亚索(157) + 璐璐(117) 触发厚护盾
    eng.set_hero("22")  # 艾希（射手）
    eng.set_enemies(["157", "117", "103", "30", "136"], source="manual")
    rec_adc = eng.shop_recommendations("22", owned_items=[])
    assert rec_adc is not None
    assert any(r["item_id"] == "6695" and r["rule_id"] == "enemy_shield_heavy" for r in rec_adc["rule_adjustments"])
    assert any(it["item_id"] == "6695" and it["rule_id"] == "enemy_shield_heavy" for it in rec_adc["items"])

    # 2) 全局护盾海克斯开关（即使没配敌方，开启后战士/刺客同样立即推荐 6695 巨蛇之牙）
    eng.set_enemies(None, source="manual")
    eng.set_hero("141")  # 凯隐
    assert eng.toggle_global_shield_encounter(True) is True
    rec_global = eng.shop_recommendations("141", owned_items=[])
    assert rec_global is not None
    assert any(r["item_id"] == "6695" and r["rule_id"] == "enemy_shield_heavy" for r in rec_global["rule_adjustments"])
    eng.stop()


def test_anti_heal_matches_hero_role_and_detects_ap_xin_zhao(tmp_path):
    """重伤按己方属性严格匹配（射手凡性/战士链锯剑/法师鬼书/坦克反甲），且能识别 AP 赵信巨量回血。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    # 模拟 Tab 记分板识别到敌方 AP 赵信（5 出裂隙制造者 4633 + 纳什之牙 3115）
    sb = {
        "enemies": [
            {"slot": 0, "hero_id": "5", "items": ["4633", "3115"], "augments": [], "kda": [6, 2, 8], "fed": False, "threat_score": 3.0},
            {"slot": 1, "hero_id": "266", "items": [], "augments": [], "kda": [3, 3, 5], "fed": False, "threat_score": 1.0},
            {"slot": 2, "hero_id": "99", "items": [], "augments": [], "kda": [2, 3, 4], "fed": False, "threat_score": 1.0},
            {"slot": 3, "hero_id": "22", "items": [], "augments": [], "kda": [2, 3, 4], "fed": False, "threat_score": 1.0},
            {"slot": 4, "hero_id": "54", "items": [], "augments": [], "kda": [1, 4, 8], "fed": False, "threat_score": 1.0},
        ],
        "allies": [],
    }
    ep = item_rules.enemy_profile(eng.store, ["5", "266", "99", "22", "54"], source="scoreboard_ocr", scoreboard=sb)
    assert ep is not None
    assert any(s["scenario_id"] == "anti_heal" for s in ep["profile"]["triggered_scenarios"])
    assert any("AP赵信" in h for s in ep["profile"]["triggered_scenarios"] if s["scenario_id"] == "anti_heal" for h in s["heroes"])

    # 验证四定位严格匹配重伤成装
    for hid, expected_iid in (("22", "3033"), ("266", "6609"), ("103", "3165"), ("516", "3075")):
        eng.set_hero(hid)
        rec = eng.shop_recommendations(hid, enemies=ep, owned_items=[])
        assert rec is not None
        heal_rules = [r for r in rec["rule_adjustments"] if r["rule_id"] == "enemy_heal_heavy"]
        assert heal_rules and heal_rules[0]["item_id"] == expected_iid, f"hero={hid} expected {expected_iid}, got {heal_rules}"
    eng.stop()


def test_ingame_overlay_hides_search_and_ally_line_and_groups_rules(tmp_path):
    """局内识别到英雄后隐藏搜索框、去掉我方阵容行、保留敌方与全局盾开关，且针对装按规则分项不混拼。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    app = PySide6.QApplication.instance() or PySide6.QApplication([])

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng._set(phase="ingame", allies=["141", "5", "40", "63", "161"])
    eng.set_hero("141")
    eng.set_enemies(["157", "117", "266", "103", "30"], source="manual")

    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        panel.update_from(eng.snapshot())
        assert panel.search_box.isHidden()
        bar_txt = panel.enemy_summary_label.text()
        assert "我方(" not in bar_txt
        assert "敌方(5)" in bar_txt
        info_txt = panel.info.text()
        assert "破盾→" in info_txt and "巨蛇之牙" in info_txt
        assert "重伤→" in info_txt
        assert not panel.btn_global_shield.isHidden()
    finally:
        panel.close()
        panel.deleteLater()
        eng.stop()
        app.processEvents()
