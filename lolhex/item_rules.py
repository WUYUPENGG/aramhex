"""基于敌方阵容的规则式出装调整（模块 C）。

约束（见 docs/ROADMAP.md 与 docs/API_CONTRACT.md）：
1. 内置统计数据不包含「对阵某敌方阵容时的装备胜率」，因此本模块完全基于英雄定位与装备属性规则。
2. 所有输出必须携带 `source="rule"` 与 `disclaimer="规则推荐 · 非统计结论"`，界面必须显式区分。
3. 只从该英雄自身已有足够样本的常出成装池中挑选（`low_sample=False` 且 `pick >= MIN_PICK`），
   绝不推荐该英雄几乎不出的冷门装备。
"""

from __future__ import annotations

RULE_DISCLAIMER = "规则推荐 · 非统计结论"
MIN_PICK = 0.015  # 至少 1.5% 持有率才进入规则推荐候选池
# 非商店直接购买的特殊/海克斯赠予装备（如金铲铲、沃格勒特的巫师帽等），不参与商店出装规则
NON_SHOP_ITEMS = {"994403", "223069", "226668", "228002"}

ROLE_CN = {
    "mage": "法师",
    "marksman": "射手",
    "assassin": "刺客",
    "fighter": "战士",
    "tank": "坦克",
    "support": "辅助",
}


def _items_damage_bias(item_ids: list[str], item_meta: dict) -> str | None:
    """根据敌方在记分板已出装备判断其真实出装方向（如 AP 卡莎、AD 凯南、肉卡尔玛）。"""
    if not item_ids or not isinstance(item_meta, dict):
        return None
    ap_pts = ad_pts = tank_pts = 0
    for iid in item_ids:
        meta = item_meta.get(str(iid))
        if not isinstance(meta, dict):
            continue
        types = set(meta.get("types") or ())
        if "SpellDamage" in types:
            ap_pts += 2 if meta.get("category") == "complete_equipment" else 1
        if types & {"Damage", "CriticalStrike", "ArmorPenetration", "AttackSpeed"}:
            ad_pts += 2 if meta.get("category") == "complete_equipment" else 1
        if types & {"Armor", "SpellBlock"} and not (types & {"SpellDamage", "Damage", "CriticalStrike"}):
            tank_pts += 2 if meta.get("category") == "complete_equipment" else 1
    if ap_pts >= 2 and ap_pts > ad_pts:
        return "ap"
    if ad_pts >= 2 and ad_pts > ap_pts:
        return "ad"
    if tank_pts >= 2 and tank_pts >= max(ap_pts, ad_pts):
        return "tank"
    return None


def enemy_profile(
    store,
    enemy_ids: list[str] | None,
    source: str = "manual",
    *,
    scoreboard: dict | None = None,
    slot_entries: list[dict] | None = None,
    confirmed: bool = True,
) -> dict | None:
    """将最多 5 个敌方英雄整理为定位画像与伤害/坦度占比；若含记分板实时 KDA/出装则叠加动态威胁。"""
    if not enemy_ids and not slot_entries:
        return None
    sb_by_hero: dict[str, dict] = {}
    if isinstance(scoreboard, dict):
        for r in scoreboard.get("enemies") or ():
            if isinstance(r, dict) and r.get("hero_id"):
                sb_by_hero[str(r["hero_id"])] = r
    ds = getattr(store, "dataset", None)
    item_meta = ds.optional_table("item_metadata.json") if ds is not None and hasattr(ds, "optional_table") else {}

    raw_items: list[tuple[str, int | None, str, float]] = []
    if slot_entries:
        for idx, entry in enumerate(slot_entries):
            if isinstance(entry, dict) and entry.get("hero_id"):
                raw_items.append((
                    str(entry["hero_id"]),
                    int(entry.get("slot", idx)),
                    str(entry.get("source") or source),
                    float(entry.get("confidence", 1.0 if (entry.get("source") or source) == "manual" else 0.9) or 0.0),
                ))
    else:
        for idx, raw in enumerate(enemy_ids or ()):
            if raw:
                raw_items.append((str(raw), idx, source, 1.0 if source == "manual" else 0.9))

    heroes: list[dict] = []
    seen: set[str] = set()
    sources_seen: list[str] = []
    for raw, slot_idx, hero_src, hero_conf in raw_items:
        if not raw:
            continue
        hid = store.resolve_hero(raw) if hasattr(store, "resolve_hero") else str(raw)
        if not hid or hid in seen:
            continue
        seen.add(hid)
        if hero_src and hero_src not in sources_seen:
            sources_seen.append(hero_src)
        h = (getattr(store, "heroes", None) or {}).get(hid) or {"id": hid, "name": hid, "roles": []}
        roles = [str(r) for r in (h.get("roles") or []) if r]
        sb_row = sb_by_hero.get(hid) or {}
        equipped = list(sb_row.get("items") or ())
        kda = sb_row.get("kda")
        fed = bool(sb_row.get("fed"))
        item_bias = _items_damage_bias(equipped, item_meta)
        heroes.append({
            "slot": slot_idx,
            "hero_id": hid,
            "name": h.get("name") or hid,
            "nick": h.get("nick") or "",
            "roles": roles,
            "source": hero_src,
            "confidence": round(float(hero_conf), 3),
            "items": equipped,
            "kda": kda,
            "fed": fed,
            "threat_score": float(sb_row.get("threat_score") or 0.0),
            "item_bias": item_bias,
        })
        if len(heroes) >= 5:
            break
    if not heroes:
        return None

    counts = {k: 0 for k in ROLE_CN}
    ap_heroes: list[str] = []
    ad_heroes: list[str] = []
    tank_heroes: list[str] = []
    support_heroes: list[str] = []
    fed_ap: list[dict] = []
    fed_ad: list[dict] = []

    for h in heroes:
        rset = set(h["roles"])
        for r in rset:
            if r in counts:
                counts[r] += 1
        bias = h.get("item_bias")
        is_ap = (bias == "ap") or (bias is None and "mage" in rset)
        is_ad = (bias == "ad") or (bias is None and (bool(rset & {"marksman", "assassin"}) or ("fighter" in rset and "mage" not in rset)))
        is_tank = (bias == "tank") or ("tank" in rset)
        if is_ap:
            ap_heroes.append(h["name"])
        if is_ad:
            ad_heroes.append(h["name"])
        if is_tank:
            tank_heroes.append(h["name"])
        if "support" in rset:
            support_heroes.append(h["name"])
        if h.get("fed"):
            kda_str = "/".join(str(x) for x in h["kda"]) if isinstance(h.get("kda"), (list, tuple)) and len(h["kda"]) == 3 else ""
            entry = {"hero_id": h["hero_id"], "name": h["name"], "kda": kda_str, "threat_score": h["threat_score"]}
            if is_ad and not is_ap:
                fed_ad.append(entry)
            elif is_ap:
                fed_ap.append(entry)
            elif is_ad:
                fed_ad.append(entry)

    fed_ad.sort(key=lambda x: -x["threat_score"])
    fed_ap.sort(key=lambda x: -x["threat_score"])

    ap_w = len(ap_heroes)
    ad_w = len(ad_heroes)
    tank_w = len(tank_heroes)
    sup_w = len(support_heroes)
    total_w = max(1, ap_w + ad_w + tank_w + sup_w)

    tags: list[str] = []
    if fed_ad:
        tags.append(f"物理核心发育({fed_ad[0]['name']})")
    if fed_ap:
        tags.append(f"法系核心发育({fed_ap[0]['name']})")
    if ap_w >= 3:
        tags.append("高法伤")
    if ad_w >= 3:
        tags.append("高物理爆发")
    if tank_w >= 2:
        tags.append("高坦度")
    if sup_w >= 2:
        tags.append("多辅助/回复")

    avg_conf = round(sum(float(h.get("confidence") or 0.0) for h in heroes) / len(heroes), 3)
    return {
        "source": source,
        "sources": sources_seen or [source],
        "confirmed": bool(confirmed),
        "confidence": avg_conf,
        "heroes": heroes,
        "profile": {
            **counts,
            "ap_count": ap_w,
            "ad_count": ad_w,
            "tank_count": tank_w,
            "support_count": sup_w,
            "ap_heroes": ap_heroes,
            "ad_heroes": ad_heroes,
            "tank_heroes": tank_heroes,
            "fed_ad_threats": fed_ad,
            "fed_ap_threats": fed_ap,
            "ratios": {
                "ap": round(ap_w / total_w, 3),
                "ad": round(ad_w / total_w, 3),
                "tank": round(tank_w / total_w, 3),
                "support": round(sup_w / total_w, 3),
            },
            "tags": tags,
        },
    }


def _hero_damage_bias(hero_roles: list[str]) -> str:
    rset = set(hero_roles or [])
    if "mage" in rset and not (rset & {"marksman", "fighter"}):
        return "ap"
    if rset & {"marksman", "fighter", "assassin"} and "mage" not in rset:
        return "ad"
    return "both"


def recommend_rule_items(
    shop_stats: dict | None,
    enemies: dict | None,
    *,
    hero_roles: list[str] | None = None,
    owned_items: set[str] | None = None,
    limit: int = 3,
) -> list[dict]:
    """根据敌方阵容画像，在英雄自身常出成装中筛出针对性规则建议（仅消费已确认敌方集合）。"""
    if not shop_stats or not enemies:
        return []
    if enemies.get("confirmed") is False:
        return []
    prof = enemies.get("profile") or {}
    items = shop_stats.get("items") or []
    owned = {str(x) for x in (owned_items or ())}
    bias = _hero_damage_bias(hero_roles or [])

    rules: list[tuple[str, tuple[str, ...], str]] = []
    fed_ad = prof.get("fed_ad_threats") or []
    fed_ap = prof.get("fed_ap_threats") or []
    if fed_ad:
        top = fed_ad[0]
        kda_part = f"({top['kda']})" if top.get("kda") else ""
        rules.append((
            "enemy_fed_ad",
            ("Armor",),
            f"敌方物理核心 {top['name']}{kda_part} 发育领先，建议提前补护甲/保命",
        ))
    if fed_ap:
        top = fed_ap[0]
        kda_part = f"({top['kda']})" if top.get("kda") else ""
        rules.append((
            "enemy_fed_ap",
            ("SpellBlock", "MagicResist"),
            f"敌方法系核心 {top['name']}{kda_part} 发育领先，建议提前补魔抗",
        ))
    if prof.get("ap_count", 0) >= 3 and not fed_ap:
        names = "、".join((prof.get("ap_heroes") or [])[:4])
        rules.append((
            "enemy_ap_heavy",
            ("SpellBlock", "MagicResist"),
            f"敌方法师定位 {prof['ap_count']} 人（{names}），建议在常出装备中提前考虑魔抗",
        ))
    if prof.get("ad_count", 0) >= 3 and not fed_ad:
        names = "、".join((prof.get("ad_heroes") or [])[:4])
        rules.append((
            "enemy_ad_heavy",
            ("Armor",),
            f"敌方物理输出 {prof['ad_count']} 人（{names}），建议在常出装备中提前考虑护甲/保命",
        ))
    if prof.get("tank_count", 0) >= 2:
        names = "、".join((prof.get("tank_heroes") or [])[:4])
        pen_types = (
            ("MagicPenetration",) if bias == "ap"
            else ("ArmorPenetration",) if bias == "ad"
            else ("MagicPenetration", "ArmorPenetration")
        )
        rules.append((
            "enemy_tank_heavy",
            pen_types,
            f"敌方坦克定位 {prof['tank_count']} 人（{names}），建议提前补出穿透装备",
        ))

    if not rules:
        return []

    eligible = [
        it for it in items
        if not it.get("low_sample")
        and (it.get("pick") or 0) >= MIN_PICK
        and str(it.get("item_id") or "") not in owned
        and str(it.get("item_id") or "") not in NON_SHOP_ITEMS
        and len(it.get("types") or []) < 8
        and it.get("category") == "complete_equipment"
    ]

    picked: list[dict] = []
    seen_ids: set[str] = set()
    for rule_id, target_types, reason in rules:
        matches = [
            it for it in eligible
            if str(it["item_id"]) not in seen_ids
            and any(t in (it.get("types") or []) for t in target_types)
        ]
        matches.sort(key=lambda x: (-(x.get("win") or 0.0), -(x.get("pick") or 0.0)))
        for it in matches[:2]:
            iid = str(it["item_id"])
            seen_ids.add(iid)
            picked.append({
                "item_id": iid,
                "name": it.get("name") or iid,
                "icon": it.get("icon"),
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "rule_id": rule_id,
                "rule_reason": reason,
                "matched_types": [t for t in (it.get("types") or []) if t in target_types],
                "base_pick": it.get("pick"),
                "base_win": it.get("win"),
                "base_games": it.get("games"),
                "low_sample": bool(it.get("low_sample")),
            })
            if len(picked) >= limit:
                return picked
    return picked
