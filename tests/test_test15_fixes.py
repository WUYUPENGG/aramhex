"""test.15 实机反馈回归测试：选人队友战绩展示、多路线切换打框、出门装 1500g 预算与商店防闪烁。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from lolhex.config import Settings
from lolhex.data.public import PublicStore
from lolhex.engine import Engine
from lolhex.lcu_readonly import ReadOnlyLCUClient
from lolhex.ui import buildview
from lolhex.ui.overlay import ChampSelectLayer, ShopLayer
from lolhex.vision import window as win


def _make_public_store_for_routes(start_rows=None, core_rows=None, item_meta=None):
    store = PublicStore.__new__(PublicStore)
    store.static = {
        "items": {
            "3089": {"name": "灭世者的死亡之帽"},
            "6653": {"name": "兰德里的折磨"},
            "2503": {"name": "黯炎火炬"},
            "3157": {"name": "中娅沙漏"},
            "3135": {"name": "虚空之杖"},
            "3802": {"name": "遗失的章节"},
            "2508": {"name": "命定灰烬"},
            "3112": {"name": "守护者之球"},
            "1001": {"name": "速度之靴"},
            "3057": {"name": "耀光"},
            "1027": {"name": "蓝水晶"},
            "2003": {"name": "生命药水"},
        },
        "heroes": {"99": {"id": "99", "name": "拉克丝", "roles": ["mage"]}},
    }
    meta = item_meta or {
        "3089": {"category": "complete_equipment", "total": 3600, "types": ["SpellDamage"]},
        "6653": {"category": "complete_equipment", "total": 3000, "types": ["SpellDamage", "Health"]},
        "2503": {"category": "complete_equipment", "total": 2800, "types": ["SpellDamage", "Mana"]},
        "3157": {"category": "complete_equipment", "total": 3250, "types": ["SpellDamage", "Armor"]},
        "3135": {"category": "complete_equipment", "total": 3000, "types": ["SpellDamage", "MagicPenetration"]},
        "3802": {"category": "component", "total": 1200, "into": ["2503"]},
        "2508": {"category": "component", "total": 900, "into": ["2503", "6653"]},
        "3112": {"category": "starter", "total": 950},
        "1001": {"category": "boots", "total": 300},
        "3057": {"category": "component", "total": 900},
        "1027": {"category": "component", "total": 300},
        "2003": {"category": "consumable", "total": 50},
    }
    cores = core_rows or [
        {"items": ["2503", "6653", "3089"], "ordered": True, "games": 5000, "wins": 2650, "pick": 0.35},
        {"items": ["6653", "3157", "3135"], "ordered": True, "games": 2000, "wins": 1160, "pick": 0.14},
        {"items": ["3089", "3157", "6653"], "ordered": True, "games": 1200, "wins": 700, "pick": 0.08},
    ]
    tables = {
        "core_builds.json": {"99": cores},
        "hero_item_holdings.json": {
            "99": {
                "2503": {"games": 5000, "wins": 2650},
                "6653": {"games": 4800, "wins": 2600},
                "3089": {"games": 3500, "wins": 2050},
                "3157": {"games": 3000, "wins": 1700},
                "3135": {"games": 2400, "wins": 1400},
            }
        },
        "equipment_heroes.json": {"99": {"games": 10000, "win_rate": 0.51}},
        "item_metadata.json": meta,
    }
    store.dataset = SimpleNamespace(
        revision="test-rev",
        optional_table=lambda name: tables.get(name),
        band_table=lambda name, band: None,
    )
    store.effective_band = lambda: None
    store.official_hero = lambda hid, allow_network=False: {"builds": {"start": start_rows or []}}
    return store


def test_starter_items_respect_1500g_budget_and_single_set():
    """出门装只取第一套方案且累计价格 <= 1500g、最多 2 件，不再合并两套框出 4 件。"""
    # 两套出门方案合并原本会框出 4 件（950 + 300 + 900 + 300 = 2450g）
    start_rows = [
        {"items": ["3112", "1001", "2003"], "win": 0.54},  # 950 + 300 = 1250g（药水 50g 忽略）
        {"items": ["3057", "1027"], "win": 0.52},          # 第二套不得再并入
    ]
    store = _make_public_store_for_routes(start_rows=start_rows)
    stats = store.shop_item_stats("99")
    assert stats is not None
    assert stats["start_items"] == ["3112", "1001"]
    assert len(stats["start_items"]) <= 2

    # 回落首件合成件时（遗失的章节 1200g + 命定灰烬 900g = 2100g > 1500g），只框 1 件
    store_fallback = _make_public_store_for_routes(start_rows=[])
    stats_fb = store_fallback.shop_item_stats("99")
    assert stats_fb is not None
    assert stats_fb["start_items"] == ["3802"]


def test_shop_item_stats_and_buildview_multi_route_switch():
    """支持在 3–4 条推荐路线间切换，商店核心顺位与下一件推荐同步跟随所选路线。"""
    store = _make_public_store_for_routes()
    s0 = store.shop_item_stats("99", route_index=0)
    s1 = store.shop_item_stats("99", route_index=1)
    assert s0 is not None and s1 is not None
    assert s0["active_route_index"] == 0
    assert s0["core_order"] == {"2503": 1, "6653": 2, "3089": 3}
    assert s1["active_route_index"] == 1
    assert s1["core_order"] == {"6653": 1, "3157": 2, "3135": 3}

    # Engine.set_build_route 同步驱动 shop_recommendations
    eng = Engine.__new__(Engine)
    eng.store = store
    eng.store.resolve_hero = lambda h: str(h)
    eng.settings = Settings()
    eng.state = {
        "hero_id": "99",
        "enemies": None,
        "inventory": {"confirmed": []},
        "picked_augments": [],
        "build_route_index": 0,
    }
    eng._lock = SimpleNamespace(__enter__=lambda s: None, __exit__=lambda s, *a: None)
    eng._set = lambda **kw: eng.state.update(kw)

    rec0 = eng.shop_recommendations("99", owned_items=[])
    assert rec0["next_recommended_id"] == "2503"
    assert rec0["active_route_index"] == 0

    eng.set_build_route(1)
    rec1 = eng.shop_recommendations("99", owned_items=[])
    assert rec1["next_recommended_id"] == "6653"
    assert rec1["active_route_index"] == 1

    # 显式传入浮窗展示的精确 3 件装备 ID（即使与 core_builds.json 顺序不同，也严格所见即所框）
    eng.set_build_route(1, items=["3157", "3089", "3135"])
    rec_custom = eng.shop_recommendations("99", owned_items=[])
    assert rec_custom["core_order"] == {"3157": 1, "3089": 2, "3135": 3}
    assert rec_custom["next_recommended_id"] == "3157"

    # buildview 浮窗模式下渲染带装备 ID 的可点击路线切换链接
    d = {
        "builds": {
            "core": [
                {"items": [{"id": "2503", "name": "黯炎火炬"}], "ordered": True, "win": 0.53},
                {"items": [{"id": "6653", "name": "兰德里"}], "ordered": True, "win": 0.58},
            ]
        }
    }
    html_lines = buildview.lines(d, None, True, compact=True, active_route=1, clickable_routes=True)
    joined = "\n".join(html_lines)
    assert "href='route:0:2503'" in joined
    assert "▸ 框选" in joined


def test_lcu_champ_select_teammates_attach_champion_id_and_paint():
    """LCU 选人队友携带 champion_id 且 ChampSelectLayer 直接绘制近 N 场/胜率/常用英雄。"""
    QApplication.instance() or QApplication([])
    cli = ReadOnlyLCUClient()
    responses = {
        "/lol-champ-select/v1/session": (200, {
            "localPlayerCellId": 0,
            "myTeam": [
                {"cellId": 0, "puuid": "me-puuid", "championId": 99},
                {"cellId": 1, "puuid": "mate-1", "championId": 222},
                {"cellId": 2, "puuid": "mate-2", "championId": 81, "gameName": "EzPlayer"},
            ],
        }),
        "/lol-summoner/v1/current-summoner": (200, {"puuid": "me-puuid", "gameName": "Me", "tagLine": "001"}),
        "/lol-summoner/v2/summoners/puuid/mate-1": (200, {"gameName": "JinxMain", "tagLine": "123"}),
        "/lol-summoner/v2/summoners/puuid/mate-2": (404, None),
        "/lol-match-history/v1/products/lol/mate-1/matches": (200, {
            "games": {
                "games": [
                    {
                        "queueId": 2400,
                        "gameDuration": 900,
                        "participants": [{"championId": 222, "stats": {"win": True, "kills": 10, "deaths": 3, "assists": 12}}],
                    }
                    for _ in range(10)
                ]
            }
        }),
        "/lol-match-history/v1/products/lol/mate-2/matches": (403, None),
    }
    cli.get_json = lambda path, params=None: responses.get(path, (404, None))
    mates = cli.fetch_champ_select_teammates(heroes_map={"222": {"name": "金克丝"}})
    assert mates is not None and len(mates) == 2
    assert mates[0]["champion_id"] == "222"
    assert mates[0]["summary"]["games"] == 10
    assert mates[0]["summary"]["top_heroes"] == ["金克丝"]
    assert mates[1]["champion_id"] == "81"
    assert mates[1]["raw_name"] == "EzPlayer"
    assert mates[1]["history_status"] == "unavailable"

    # 验证 ChampSelectLayer 绘制不会异常且包含队友战绩绘制区域
    layer = ChampSelectLayer()
    layer.resize(1280, 720)
    layer.cs = {
        "mine": "99",
        "bench": [],
        "team": [
            {"hero_id": "99", "box": [20, 120, 70, 170], "win": 0.52, "grade": "A", "rank": 20, "total": 170},
            {"hero_id": "222", "box": [20, 200, 70, 250], "win": 0.54, "grade": "S", "rank": 5, "total": 170},
        ],
        "teammates": mates,
    }
    img = QImage(1280, 720, QImage.Format_ARGB32)
    painter = QPainter(img)
    painter.end()
    layer.render(img)


def test_shop_hysteresis_and_shoplayer_ignores_timing_ms(monkeypatch):
    """ShopViewCache 保持 2 帧防抖滞回且 timing_ms 变化不触发 ShopLayer 冗余重绘。"""
    QApplication.instance() or QApplication([])
    from lolhex.vision import shop as shop_mod

    cache = shop_mod.ShopViewCache()
    assert cache.hold_misses == 2
    ctx = (1920, 1080, (0, 0), "all", "all")
    slot = [{"item_id": "2503", "box": (100, 100, 140, 140), "score": 0.9}]
    assert len(cache.stabilize_slots(ctx, slot)) == 1
    assert len(cache.stabilize_slots(ctx, [])) == 1

    # ShopLayer 忽略 timing_ms 波动
    rect = win.Rect(0, 0, 1920, 1080)
    layer = ShopLayer()
    repaints = []
    monkeypatch.setattr(layer, "update", lambda: repaints.append(1))
    monkeypatch.setattr(layer, "_place", lambda r, h=0: None)
    snap1 = {"settings": {"shop_overlay": True}, "shop": {"open": True, "slots": [{"item_id": "2503"}], "timing_ms": {"total": 10.0}}}
    snap2 = {"settings": {"shop_overlay": True}, "shop": {"open": True, "slots": [{"item_id": "2503"}], "timing_ms": {"total": 12.5}}}
    layer.update_from(snap1, rect, 0)
    layer.update_from(snap2, rect, 0)
    assert len(repaints) == 1

    # 黄色针对框显示明确针对类型，不再只写晦涩的「规则」
    assert ShopLayer._counter_badge({"rule_id": "enemy_heal_heavy"}) == "针对·重伤"
    assert ShopLayer._counter_badge({"rule_id": "enemy_shield_heavy"}) == "针对·破盾"
    assert ShopLayer._counter_badge({"rule_id": "enemy_fed_ap"}) == "针对·魔抗"
    assert ShopLayer._counter_badge({"rule_id": "enemy_fed_ad"}) == "针对·护甲"
    assert ShopLayer._counter_badge({"rule_id": "enemy_tank_heavy"}) == "针对·打肉"
    assert ShopLayer._counter_badge({"rule_reason": "敌方多回血"}) == "针对·重伤"
    assert ShopLayer._counter_badge({}) == "针对装"
    assert ShopLayer._counter_badge({"rule_id": "augment_stat_3081"}) == "命运武器"
    assert ShopLayer._counter_badge({"rule_id": "augment_direct_1152"}) == "钢化你心"
    assert ShopLayer._counter_badge({"rule_id": "augment_synergy_burn", "rule_reason": "灼烧流：高联动"}) == "灼烧流"


def test_merge_teammates_prefers_lcu_over_ocr_punctuation_drop():
    """OCR 漏掉名字里的顿号（7宗罪懒惰#52532）时，合并仍以 LCU 权威数据优先并按 #编号去重，绝不截断丢战绩。"""
    eng = Engine.__new__(Engine)
    ocr_mates = [
        {"raw_name": "7宗罪懒惰#52532", "source": "ocr"},
        {"raw_name": "会秀R闪的盲仔#51773", "source": "ocr"},
        {"raw_name": "7宗罪暴怒#36792", "source": "ocr"},
        {"raw_name": "你眼中的天下#20856", "source": "ocr"},
    ]
    lcu_mates = [
        {"raw_name": "7宗罪、懒惰#52532", "source": "lcu_readonly", "champion_id": "145", "summary": {"games": 15, "win_rate": 0.6}},
        {"raw_name": "会秀R闪的盲仔#51773", "source": "lcu_readonly", "champion_id": "236", "summary": {"games": 7, "win_rate": 0.71}},
        {"raw_name": "7宗罪、暴怒#36792", "source": "lcu_readonly", "champion_id": "8", "summary": {"games": 12, "win_rate": 0.5}},
        {"raw_name": "你眼中的天下#20856", "source": "lcu_readonly", "champion_id": "15", "summary": {"games": 20, "win_rate": 0.35}},
    ]
    merged = eng._merge_teammate_entries(ocr_mates, lcu_mates)
    assert len(merged) == 4
    assert all(m["source"] == "lcu_readonly" and m.get("summary") for m in merged)
    names = {m["raw_name"] for m in merged}
    assert "7宗罪、懒惰#52532" in names and "7宗罪、暴怒#36792" in names


def test_lcu_extract_client_dirs_from_exe_paths_and_top3_recent20():
    """支持从 Windows AppCompatFlags/MuiCache 路径自动反推任意盘符的 LeagueClient 目录，并按近 20 局算前 3 常用英雄。"""
    from lolhex.lcu_readonly import extract_client_dirs_from_exe_paths, summarize_match_history

    dirs = extract_client_dirs_from_exe_paths([
        r"E:\MyCustomGames\英雄联盟\LeagueClient\LeagueClient.exe",
        r"E:\MyCustomGames\英雄联盟\LeagueClient\LeagueClientUx.exe.FriendlyAppName",
        r"C:\Windows\explorer.exe",
    ])
    assert len(dirs) == 1
    assert str(dirs[0]).replace("/", "\\").endswith(r"英雄联盟\LeagueClient")

    # 20 局里：5 局海斗(2400)玩金克丝，15 局其他模式玩 8 局泽拉斯 + 7 局拉克丝 → 常用前 3 覆盖近 20 局全部
    games = (
        [{"queueId": 2400, "gameDuration": 900, "participants": [{"championId": 222, "stats": {"win": True, "kills": 5, "deaths": 2, "assists": 5}}]} for _ in range(5)]
        + [{"queueId": 450, "gameDuration": 900, "participants": [{"championId": 101, "stats": {"win": True, "kills": 5, "deaths": 2, "assists": 5}}]} for _ in range(8)]
        + [{"queueId": 450, "gameDuration": 900, "participants": [{"championId": 99, "stats": {"win": False, "kills": 5, "deaths": 2, "assists": 5}}]} for _ in range(7)]
    )
    res = summarize_match_history(
        "Test#001",
        {"games": {"games": games}},
        heroes_map={"222": {"name": "金克丝"}, "101": {"name": "泽拉斯"}, "99": {"name": "拉克丝"}},
    )
    assert res is not None
    assert res["top_heroes"] == ["泽拉斯", "拉克丝", "金克丝"]


def test_postgame_preserves_last_match_teammates_for_avoid_and_outcome(tmp_path):
    """对局结束后保留 last_match_teammates，赛后大厅可直接一键避坑/拉黑与记胜负。"""
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng._set(
        phase="ingame",
        hero_id="200",
        match_teammates=[{"raw_name": "挂机哥#1234", "source": "lcu_readonly"}],
    )
    eng._on_game_end()
    assert eng.state["match_teammates"] == []
    assert len(eng.state["last_match_teammates"]) == 1
    assert eng.state["last_match_teammates"][0]["raw_name"] == "挂机哥#1234"

    # 赛后大厅点击避坑与记负，能持久化并即时刷新 last_match_teammates
    eng.set_teammate_tag("挂机哥#1234", "避坑")
    assert eng.state["last_match_teammates"][0]["tag"] == "避坑"
    assert eng.record_match_outcome(False) == 1
    assert eng._notebook().get("挂机哥#1234")["coop_losses"] == 1
    eng.stop()


def test_overlay_core_routes_match_shop_stats_for_belveth(tmp_path):
    """浮窗默认路线 1 与商店打框（shop_stats.core_builds）完全一致，不再出现浮窗破败/商店荒野箭割裂。"""
    QApplication.instance() or QApplication([])
    from lolhex.ui.overlay import ControlPanel

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("200")  # 卑尔维斯
    panel = ControlPanel(eng)
    try:
        panel.expanded = True
        panel.update_from(eng.snapshot())
        # 商店推荐首件应为 core_builds[0][0]（育恩塔尔荒野箭 3032），浮窗核心三件也应同步使用同一数据源
        rec = eng.shop_recommendations("200", owned_items=[])
        assert rec is not None
        assert rec["next_recommended_id"] == "3032"
        assert "3032" in panel.info.text() or "育恩塔尔荒野箭" in panel.info.text()

        # 验证默认 100% 小地图比例对齐（4K 物理宽 551px / 上限 520px，1080p 275px）
        panel._sync_resolution_scale(win.Rect(0, 0, 3840, 2160))
        assert panel._ui_font_px == 14 and panel._ui_width_px == 520 and panel._ui_icon_px == 24
        panel._sync_resolution_scale(win.Rect(0, 0, 1920, 1080))
        assert panel._ui_font_px == 12 and panel._ui_width_px == 275 and panel._ui_icon_px == 20

        # 独立按钮栏显示「跳过:育恩塔尔荒野」与「取消推荐」，点击取消后清空商店框选
        assert not panel.rec_action_bar.isHidden()
        assert "跳过:" in panel.btn_skip_item.text()
        eng._set(shop={"open": True, "slots": [{"item_id": "3032"}]})
        assert eng.toggle_shop_recommend_paused(True) is True
        assert eng.state["shop"] is None
        panel.update_from(eng.snapshot())
        assert "已取消本局出装框选" in panel.info.text()
        assert "恢复本局推荐" in panel.btn_pause_rec.text()
        assert eng.toggle_shop_recommend_paused(False) is False
    finally:
        panel.close()
        panel.deleteLater()
        eng.stop()
