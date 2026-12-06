"""根据最新内置统计数据与策略规则生成并更新 lolhex/data/item_knowledge.json。

    python scripts/update_item_knowledge.py

功能定位（与 scripts/update_data.py、scripts/update_static.py 同级）：
- 输入 1：lolhex/data/bundled/ 最新海克斯大乱斗全量统计（hero_item_holdings / equipment_heroes / item_metadata / latest.json）；
- 输入 2：lolhex/data/static_bundled.json 最新英雄/装备/海克斯官方名称与定位；
- 输入 3：scripts/item_knowledge_rules.json 人工维护的针对场景与海克斯流派规则骨架；
- 输出：lolhex/data/item_knowledge.json（独立维护的出装知识文件，附带当前版本实时胜率、价格、覆盖英雄数与低性价比陷阱列表）。

每次上游数据（update_data.py）或腾讯官方资料（update_static.py）定时更新后，执行本脚本即可自动同步最新版本的出装知识库。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BUNDLED_DIR = ROOT / "lolhex" / "data" / "bundled"
STATIC_PATH = ROOT / "lolhex" / "data" / "static_bundled.json"
RULES_PATH = ROOT / "scripts" / "item_knowledge_rules.json"
OUT_PATH = ROOT / "lolhex" / "data" / "item_knowledge.json"

ROLES = ("fighter", "assassin", "mage", "marksman", "tank", "support")


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build_knowledge(
    *,
    bundled_dir: Path = BUNDLED_DIR,
    static_path: Path = STATIC_PATH,
    rules_path: Path = RULES_PATH,
) -> dict:
    manifest = _load_json(bundled_dir / "latest.json")
    holdings = _load_json(bundled_dir / "hero_item_holdings.json")
    eq_heroes = _load_json(bundled_dir / "equipment_heroes.json")
    item_meta = _load_json(bundled_dir / "item_metadata.json")
    static = _load_json(static_path)
    rules = _load_json(rules_path)

    heroes = static.get("heroes") or {}
    static_items = static.get("items") or {}
    static_augs = static.get("augments") or {}

    # 1) 汇总全英雄大乱斗真实对局装备数据 + 分职业高性价比核心池
    tot_games: Counter[str] = Counter()
    tot_wins: Counter[str] = Counter()
    hero_cov_5pct: Counter[str] = Counter()
    role_games: dict[str, Counter[str]] = defaultdict(Counter)
    role_wins: dict[str, Counter[str]] = defaultdict(Counter)
    role_heroes: dict[str, Counter[str]] = defaultdict(Counter)

    for hid, items in holdings.items():
        if not isinstance(items, dict):
            continue
        h_total = int((eq_heroes.get(hid) or {}).get("games") or 0)
        h_roles = [r for r in ((heroes.get(hid) or {}).get("roles") or ()) if r in ROLES]
        for iid, st in items.items():
            if not isinstance(st, dict):
                continue
            g, w = int(st.get("games") or 0), int(st.get("wins") or 0)
            if g <= 0 or w < 0 or w > g:
                continue
            sid = str(iid)
            tot_games[sid] += g
            tot_wins[sid] += w
            if h_total > 0 and g >= h_total * 0.05:
                hero_cov_5pct[sid] += 1
            for role in h_roles:
                role_games[role][sid] += g
                role_wins[role][sid] += w
                if h_total > 0 and g >= h_total * 0.05:
                    role_heroes[role][sid] += 1

    def _item_info(iid: str) -> dict:
        sid = str(iid)
        im = item_meta.get(sid) or {}
        si = static_items.get(sid) or {}
        g = tot_games.get(sid, 0)
        w = tot_wins.get(sid, 0)
        price = im.get("total")
        if price is None:
            raw_p = si.get("total") or si.get("price")
            try:
                price = int(raw_p) if raw_p is not None else None
            except (TypeError, ValueError):
                price = None
        return {
            "item_id": sid,
            "name": si.get("name") or im.get("name") or sid,
            "price": price,
            "category": im.get("category") or "other",
            "types": list(im.get("types") or ()),
            "games": g,
            "win": round(w / g, 4) if g > 0 else None,
            "heroes_5pct": hero_cov_5pct.get(sid, 0),
        }

    # 分职业高性价比核心池：只取商店可直接购买的成装（排除海克斯赠予/非商店装）、覆盖 >= 5 个同职业英雄且局数 >= 100,000
    from lolhex.item_rules import NON_SHOP_ITEMS

    high_value_pool: dict[str, list[dict]] = {}
    for role in ROLES:
        cands = []
        for sid, g in role_games[role].items():
            if sid in NON_SHOP_ITEMS:
                continue
            im = item_meta.get(sid) or {}
            if im.get("category") != "complete_equipment":
                continue
            price_val = im.get("total")
            if isinstance(price_val, (int, float)) and price_val > 4000:
                continue
            if g < 100_000 or role_heroes[role][sid] < 5:
                continue
            wr = role_wins[role][sid] / g
            info = _item_info(sid)
            cands.append({
                "item_id": sid,
                "name": info["name"],
                "price": info["price"],
                "role_win": round(wr, 4),
                "role_games": g,
                "role_heroes_5pct": role_heroes[role][sid],
                "types": info["types"],
            })
        cands.sort(key=lambda x: (-x["role_win"], -x["role_games"]))
        high_value_pool[role] = cands[:12]

    # 2) 富化针对场景知识（绑定实时版本价格、胜率、英雄名与海克斯名）
    counter_scenarios: dict[str, dict] = {}
    for code, cfg in (rules.get("counter_scenarios") or {}).items():
        items_by_role: dict[str, list[dict]] = {}
        for rkey, rows in (cfg.get("items_by_role") or {}).items():
            enriched_rows = []
            for row in rows:
                iid = str(row["item_id"])
                info = _item_info(iid)
                enriched_rows.append({
                    "item_id": iid,
                    "name": info["name"],
                    "price": info["price"],
                    "stage": row.get("stage") or ("component" if info["category"] != "complete_equipment" else "complete"),
                    "win": info["win"],
                    "games": info["games"],
                    "heroes_5pct": info["heroes_5pct"],
                    "note": row.get("note") or "",
                })
            items_by_role[rkey] = enriched_rows

        trig_enemies = [str(h) for h in (cfg.get("trigger_enemies") or ()) if str(h) in heroes]
        trig_items = [str(i) for i in (cfg.get("trigger_items") or ()) if str(i) in static_items or str(i) in item_meta]
        trig_augs = [
            {"id": str(a), "name": (static_augs.get(str(a)) or {}).get("name") or str(a)}
            for a in (cfg.get("trigger_augments") or ())
            if str(a) in static_augs
        ]
        avoid_rows = []
        for aid in cfg.get("avoid_early_complete") or ():
            info = _item_info(str(aid))
            avoid_rows.append({"item_id": info["item_id"], "name": info["name"], "win": info["win"], "price": info["price"]})

        counter_scenarios[code] = {
            "label": cfg.get("label") or code,
            "priority": int(cfg.get("priority") or 50),
            "prefer_component_first": bool(cfg.get("prefer_component_first", False)),
            "advice": cfg.get("advice") or "",
            "trigger_enemies": trig_enemies,
            "trigger_items": trig_items,
            "trigger_augments": trig_augs,
            "avoid_early_complete": avoid_rows,
            "items_by_role": items_by_role,
        }

    # 3) 富化海克斯流派联动知识
    augment_synergies: dict[str, dict] = {}
    for code, cfg in (rules.get("augment_synergies") or {}).items():
        augs_list = [
            {"id": str(a), "name": (static_augs.get(str(a)) or {}).get("name") or str(a)}
            for a in (cfg.get("augment_ids") or ())
            if str(a) in static_augs
        ]
        boost_list = []
        for iid in cfg.get("boost_items") or ():
            info = _item_info(str(iid))
            boost_list.append({
                "item_id": info["item_id"],
                "name": info["name"],
                "price": info["price"],
                "win": info["win"],
            })
        augment_synergies[code] = {
            "label": cfg.get("label") or code,
            "augments": augs_list,
            "boost_items": boost_list,
            "note": cfg.get("note") or "",
        }

    # 3.5) 富化「升级类/装备池联动」海克斯知识（如 1996 升级：耀光 → 按英雄出装概率选三项/巫妖/冰拳等）
    item_pool_synergies: dict[str, dict] = {}
    for aug_id, cfg in (rules.get("item_pool_synergies") or {}).items():
        aid = str(aug_id)
        if aid not in static_augs:
            continue
        pool_list = []
        for iid in cfg.get("pool_items") or ():
            info = _item_info(str(iid))
            pool_list.append({
                "item_id": info["item_id"],
                "name": info["name"],
                "price": info["price"],
                "win": info["win"],
            })
        if pool_list:
            item_pool_synergies[aid] = {
                "augment_id": aid,
                "augment_name": (static_augs.get(aid) or {}).get("name") or aid,
                "label": cfg.get("label") or (static_augs.get(aid) or {}).get("name") or aid,
                "priority_override": bool(cfg.get("priority_override", True)),
                "pool_items": pool_list,
                "note": cfg.get("note") or "",
            }

    # 4) 自动计算低性价比成装陷阱表（局数高但胜率显著偏低）
    trap_cfg = rules.get("trap_thresholds") or {}
    min_trap_games = int(trap_cfg.get("min_games", 200_000))
    max_trap_wr = float(trap_cfg.get("max_win_rate", 0.455))
    trap_items: list[dict] = []
    for sid, g in tot_games.items():
        im = item_meta.get(sid) or {}
        if im.get("category") != "complete_equipment" or g < min_trap_games:
            continue
        wr = tot_wins[sid] / g
        if wr <= max_trap_wr:
            info = _item_info(sid)
            trap_items.append({
                "item_id": sid,
                "name": info["name"],
                "price": info["price"],
                "win": round(wr, 4),
                "games": g,
            })
    trap_items.sort(key=lambda x: x["win"])

    return {
        "schema_version": int(rules.get("schema_version") or 1),
        "generated": datetime.now().strftime("%Y-%m-%d"),
        "patch": str(manifest.get("patch") or static.get("patch") or ""),
        "dataset_seq": manifest.get("seq"),
        "dataset_snapshot": str(manifest.get("snapshot_at") or ""),
        "static_generated": str(static.get("generated") or ""),
        "disclaimer": str(rules.get("disclaimer") or "规则知识 · 非统计结论"),
        "high_value_pool": high_value_pool,
        "counter_scenarios": counter_scenarios,
        "augment_synergies": augment_synergies,
        "item_pool_synergies": item_pool_synergies,
        "trap_items": trap_items,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成/更新独立出装知识文件 lolhex/data/item_knowledge.json")
    ap.add_argument("--out", type=Path, default=OUT_PATH, help="输出 JSON 路径")
    args = ap.parse_args(argv)
    knowledge = build_knowledge()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(knowledge, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8", newline="\n")
    print(
        f"出装知识库已更新：{args.out.name}（版本 {knowledge['patch']} / seq {knowledge['dataset_seq']} / "
        f"官方资料 {knowledge['static_generated']}；针对场景 {len(knowledge['counter_scenarios'])} 类，"
        f"流派联动 {len(knowledge['augment_synergies'])} 类，低性价比陷阱 {len(knowledge['trap_items'])} 件）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
