"""第二阶段测试：本机 2999 纯只读实时属性、暴击溢出预警、750g 属性建议与耀光等装备池联动。"""

from __future__ import annotations

import pytest

from lolhex import item_rules, live_client, live_stats_advisor
from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.ui.overlay import ShopLayer


def test_live_client_readonly_whitelist():
    assert live_client.assert_live_readonly_path("/liveclientdata/activeplayer") == "/liveclientdata/activeplayer"
    assert live_client.assert_live_readonly_path("liveclientdata/playerlist") == "/liveclientdata/playerlist"
    with pytest.raises(live_client.LiveClientReadOnlyError):
        live_client.assert_live_readonly_path("/liveclientdata/allgamedata")
    with pytest.raises(live_client.LiveClientReadOnlyError):
        live_client.assert_live_readonly_path("/lol-champ-select/v1/session")


def test_live_client_parse_active_player_and_player_list():
    # 兼容 0..1 与 0..100 两种暴击率口径
    p1 = live_client.parse_active_player({
        "riotId": "Tester#1234",
        "level": 14,
        "currentGold": 1850.5,
        "championStats": {
            "attackDamage": 285.2,
            "abilityPower": 0,
            "attackSpeed": 1.62,
            "critChance": 0.75,
            "maxHealth": 2210,
            "armor": 88,
            "magicResist": 54,
        },
    })
    assert p1 is not None
    assert p1["crit_chance"] == pytest.approx(0.75)
    assert p1["attack_damage"] == pytest.approx(285.2)
    assert p1["current_gold"] == pytest.approx(1850.5)

    p2 = live_client.parse_active_player({
        "summonerName": "MagePlayer",
        "level": 11,
        "currentGold": 750,
        "championStats": {"abilityPower": 360, "attackDamage": 68, "critChance": 80.0},
    })
    assert p2 is not None
    assert p2["crit_chance"] == pytest.approx(0.8)

    plist = live_client.parse_player_list(
        [
            {
                "riotId": "Tester#1234",
                "team": "ORDER",
                "items": [
                    {"itemID": 3031},
                    {"itemID": 3094},
                    {"itemID": 2052},  # 魄罗佳肴，应过滤
                    {"itemID": 3340},  # 饰品，应过滤
                ],
            },
            {
                "riotId": "Enemy#9999",
                "team": "CHAOS",
                "championName": "DrMundo",
                "items": [{"itemID": 3084}],
                "scores": {"kills": 5, "deaths": 2, "assists": 10},
            },
        ],
        active_riot_id="Tester#1234",
    )
    assert plist is not None
    assert plist["owned_items"] == ["3031", "3094"]
    assert len(plist["enemies"]) == 1
    assert plist["enemies"][0]["items"] == ["3084"]


def test_crit_overflow_warning_and_infinity_edge_exemption():
    # 75% + 25% = 100% 不溢出
    assert live_stats_advisor.crit_overflow_warning({"crit_chance": 0.75}, added_crit=0.25) is None
    # 80% + 25% = 105% 触发溢出预警
    warn = live_stats_advisor.crit_overflow_warning({"crit_chance": 0.80}, added_crit=0.25)
    assert warn is not None
    assert warn["overflow"] is True
    assert warn["overflow_pct"] == 5
    assert "暴击" in warn["short_badge"]
    # 持有 1336（升级：无尽之刃）时不报暴击溢出
    assert live_stats_advisor.crit_overflow_warning(
        {"crit_chance": 1.0}, picked_augments=["1336"], added_crit=0.25,
    ) is None


def test_recommend_stat_anvil_priorities():
    ap_adv = live_stats_advisor.recommend_stat_anvil(
        {"ability_power": 340, "attack_damage": 65, "crit_chance": 0.0},
        hero_roles=["mage"],
    )
    assert ap_adv is not None
    assert ap_adv["priorities"][0] == "法术强度"

    crit_full_adv = live_stats_advisor.recommend_stat_anvil(
        {"attack_damage": 310, "ability_power": 0, "crit_chance": 1.0, "attack_speed": 1.8},
        hero_roles=["marksman"],
    )
    assert crit_full_adv is not None
    assert crit_full_adv["crit_full"] is True
    assert "暴击几率" in crit_full_adv["avoid"]
    assert "暴击几率" not in crit_full_adv["priorities"]
    assert crit_full_adv["crit_warning"] is not None

    tank_adv = live_stats_advisor.recommend_stat_anvil(
        {"max_health": 4300, "armor": 195, "magic_resist": 130, "attack_damage": 110, "ability_power": 0},
        hero_roles=["tank"],
    )
    assert tank_adv is not None
    assert tank_adv["priorities"][0] == "生命值"


def test_item_pool_synergy_upgrade_sheen_selects_hero_best_item():
    # 1996 升级：耀光：法师英雄（巫妖选取率高）优先巫妖之祸 3100
    mage_stats = {
        "items": [
            {"item_id": "3100", "name": "巫妖之祸", "category": "complete_equipment", "pick": 0.42, "win": 0.56},
            {"item_id": "3078", "name": "三相之力", "category": "complete_equipment", "pick": 0.02, "win": 0.48},
        ]
    }
    mage_res = item_rules.recommend_augment_synergy_items(mage_stats, ["1996"])
    assert mage_res and mage_res[0]["item_id"] == "3100"
    assert mage_res[0]["rule_id"] == "augment_pool_1996"
    assert mage_res[0]["badge_label"] == "升级耀光"
    assert ShopLayer._counter_badge(mage_res[0]) == "升级耀光"

    # 战士英雄（三相选取率高）优先三相之力 3078
    fighter_stats = {
        "items": [
            {"item_id": "3078", "name": "三相之力", "category": "complete_equipment", "pick": 0.55, "win": 0.54},
            {"item_id": "3100", "name": "巫妖之祸", "category": "complete_equipment", "pick": 0.01, "win": 0.45},
        ]
    }
    fighter_res = item_rules.recommend_augment_synergy_items(fighter_stats, ["1996"])
    assert fighter_res and fighter_res[0]["item_id"] == "3078"
    assert fighter_res[0]["badge_label"] == "升级耀光"

    # 已经拥有任意一件耀光成装时，不再重复推荐
    already_owned = item_rules.recommend_augment_synergy_items(
        fighter_stats, ["1996"], owned_items={"3078"},
    )
    assert already_owned == []


def test_engine_fuses_live_stats_owned_items_and_crit_overflow(tmp_path):
    class _StubStore:
        heroes = {"22": {"id": "22", "name": "艾希", "roles": ["marksman"]}}
        augments = {"1047": {"id": "1047", "name": "关键暴击", "desc": "获得暴击几率"}}

        def resolve_hero(self, raw):
            return str(raw)

        def shop_item_stats(self, hid, route_index=0, route_items=None):
            return {
                "hero_id": hid,
                "band_label": "全体",
                "total_games": 5000,
                "base_win": 0.52,
                "core_order": ["3031", "3094"],
                "items": [
                    {
                        "item_id": "3031",
                        "name": "无尽之刃",
                        "category": "complete_equipment",
                        "types": ["Damage", "CriticalStrike"],
                        "order": 1,
                        "pick": 0.65,
                        "win": 0.55,
                        "games": 1000,
                        "low_sample": False,
                    },
                    {
                        "item_id": "3094",
                        "name": "疾射火炮",
                        "category": "complete_equipment",
                        "types": ["AttackSpeed", "CriticalStrike"],
                        "order": 2,
                        "pick": 0.52,
                        "win": 0.54,
                        "games": 800,
                        "low_sample": False,
                    },
                ],
                "core_builds": [],
                "starter_sets": [],
            }

    s = Settings()
    s._persist = False
    eng = Engine(s, home=tmp_path, store=_StubStore())
    eng.state["hero_id"] = "22"
    advice = eng.update_live_stats({
        "attack_damage": 290,
        "ability_power": 0,
        "attack_speed": 1.7,
        "crit_chance": 0.85,
        "owned_items": ["3031"],
    })
    assert advice is not None
    assert advice["crit_warning"] is not None

    rec = eng.shop_recommendations("22")
    assert rec is not None
    by_id = {x["item_id"]: x for x in rec["items"]}
    # 2999 返回的已购装备 3031 自动融合为 owned=True
    assert by_id["3031"]["owned"] is True
    # 未购暴击装 3094 标出暴击溢出预警
    assert by_id["3094"]["crit_overflow"] is True
    assert by_id["3094"]["crit_warning"] is not None
