from __future__ import annotations

import json

from scripts import p0_build_audit as audit


def _meta(*ids: str, boots: bool = False) -> dict:
    return {iid: {"name": iid, "types": ["Boots"] if boots else []} for iid in ids}


def _up(core: list[dict], metadata: dict | None = None) -> dict:
    return {
        "folder": "fixture",
        "manifest": {"patch": "16.23", "seq": 24, "snapshot_at": "2026-12-01T18:00:00+08:00", "matches": 1},
        "heroes": {"1": {"name": "安妮"}},
        "core": {"1": core},
        "items": {"1": {}},
        "holdings": {"1": {}},
        "metadata": metadata or _meta("3118", "6653", "3116", "3003", "123430", "3020", "1056"),
        "augment_items": {"1": {"3081": {}}},
    }


def _qq(core: list[dict], *, full: list[dict] | None = None, shoes: list[dict] | None = None,
        start: list[dict] | None = None) -> dict:
    return {
        "date": "20261204",
        "builds": {
            "core": core,
            "full": full or [],
            "shoes": shoes or [],
            "start": start or [],
            "first": [],
        },
    }


def test_canonical_items_normalizes_upgrade_and_mode_variants():
    assert audit.canonical_items(["3040", "3430", "3003", "1056"]) == ("3003", "123430", "3003", "1056")


def test_compare_hero_counts_exact_and_reordered_routes():
    up = _up([{"items": ["3118", "6653", "3116"], "win": 0.55, "pick": 0.10}])
    qq = _qq([{"items": ["3118", "6653", "3116"], "win": 0.54, "pick": 0.11}])
    row = audit.compare_hero("1", "安妮", up["core"]["1"], qq)
    assert row["route_exact"] is True
    assert row["route_same_set"] is True
    assert row["top_jaccard"] == 1.0

    qq2 = _qq([{"items": ["3118", "3116", "6653"], "win": 0.54, "pick": 0.11}])
    row2 = audit.compare_hero("1", "安妮", up["core"]["1"], qq2)
    assert row2["route_exact"] is False
    assert row2["route_same_set"] is True
    assert row2["top_jaccard"] == 1.0


def test_compare_hero_marks_partial_overlap():
    up = _up([{"items": ["3074", "3073", "6333"], "win": 0.55, "pick": 0.10}])
    qq = _qq([{"items": ["6631", "3073", "6333"], "win": 0.54, "pick": 0.11}])
    row = audit.compare_hero("1", "奥拉夫", up["core"]["1"], qq)
    assert row["route_same_set"] is False
    assert row["top_jaccard"] == 0.5


def test_audit_flags_core_route_not_sorted_by_wilson_lower():
    up = _up([
        {"items": ["3118", "4005", "4628"], "games": 100, "wins": 42, "win": 0.42, "pick": 0.1},
        {"items": ["3032", "3085", "3031"], "games": 1000, "wins": 500, "win": 0.50, "pick": 0.02},
    ])
    report = audit.audit(up, {"1": _qq([{"items": ["3118", "4005", "4628"], "win": 0.42, "pick": 0.1}])})
    assert report["summary"]["route_order_exceptions"] == 1
    row = report["examples"]["route_order_exceptions"][0]
    assert row["first_items"] == ["3118", "4005", "4628"]
    assert row["best_items"] == ["3032", "3085", "3031"]
    assert row["same_set"] is False


def test_audit_flags_alias_unknown_boots_and_start_items():
    up = _up(
        [{"items": ["3003", "123430", "3003"], "win": 0.55, "pick": 0.10}],
        metadata=_meta("3003", "123430", "3020"),
    )
    qq = _qq(
        [{"items": ["3040", "3430", "3020"], "win": 0.54, "pick": 0.11}],
        full=[{"items": ["3040", "3430", "999999"], "win": 0.5, "pick": 0.1}],
        shoes=[{"item": "3020", "win": 0.5, "pick": 0.2}, {"item": "3999", "win": 0.5, "pick": 0.1}],
        start=[{"items": ["1056"], "win": 0.5, "pick": 0.3}],
    )
    report = audit.audit(up, {"1": qq})
    s = report["summary"]
    assert s["unknown_ids"] == {"999999": 1}
    assert s["boots_unknown"] == {"3999": 1}
    assert s["start_unknown"] == {"1056": 1}
    assert s["alias_ids"] == {"3040": 1, "3430": 1}
    assert report["heroes"][0]["qq_routes"][0] == ["3003", "123430", "3020"]


def test_audit_report_renders_markdown():
    up = _up([{"items": ["3118", "6653", "3116"], "win": 0.55, "pick": 0.10}])
    report = audit.audit(up, {"1": _qq([{"items": ["3118", "6653", "3116"], "win": 0.54, "pick": 0.11}])})
    text = audit.render_markdown(report)
    assert text.startswith("# P0 出装数据审计")
    assert "顺序完全一致" in text
    assert "完整逐英雄结果" in text


def test_parse_qq_uses_existing_tencent_parser():
    raw = {
        "code": 0,
        "data": {"_fieldValues": {"R1": json.dumps({
            "itemcore_json": json.dumps({"1": {"itemcore": "3118&6653&3116", "winrate": 5500, "showrate": 1000}}),
            "itemover_rec": "1_3118,6653,3116_0.10_0.55",
            "itemshoes": "3020$0.2$0.55",
            "itemout": "1056,2003$0.3$0.52",
            "dtstatdate": "20261204",
        }, ensure_ascii=False)}},
    }
    qq = audit.parse_qq(raw)
    assert qq["date"] == "20261204"
    assert qq["builds"]["core"][0]["items"] == ["3118", "6653", "3116"]
    assert qq["builds"]["core"][0]["win"] == 0.55
    assert qq["builds"]["shoes"][0]["item"] == "3020"
    assert qq["builds"]["start"][0]["items"] == ["1056", "2003"]
