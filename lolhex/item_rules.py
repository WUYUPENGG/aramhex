"""基于敌方阵容的规则式出装调整（模块 C）。

约束（见 docs/ROADMAP.md 与 docs/API_CONTRACT.md）：
1. 内置统计数据不包含「对阵某敌方阵容时的装备胜率」，因此本模块完全基于英雄定位与装备属性规则。
2. 所有输出必须携带 `source="rule"` 与 `disclaimer="规则推荐 · 非统计结论"`，界面必须显式区分。
3. 只从该英雄自身已有足够样本的常出成装池中挑选（`low_sample=False` 且 `pick >= MIN_PICK`），
   绝不推荐该英雄几乎不出的冷门装备。
"""

from __future__ import annotations

import json
from pathlib import Path

RULE_DISCLAIMER = "规则推荐 · 非统计结论"
BUNDLED_KNOWLEDGE = Path(__file__).resolve().parent / "data" / "item_knowledge.json"
_KNOWLEDGE_CACHE: tuple[Path, float, dict] | None = None


def load_item_knowledge(override_path: Path | None = None) -> dict:
    """加载独立维护的出装知识文件（优先读取本地热更新覆盖文件，否则读内置 lolhex/data/item_knowledge.json）。"""
    global _KNOWLEDGE_CACHE
    target = override_path if (override_path is not None and override_path.is_file()) else BUNDLED_KNOWLEDGE
    if not target.is_file():
        return {}
    try:
        mtime = target.stat().st_mtime
        if _KNOWLEDGE_CACHE is not None and _KNOWLEDGE_CACHE[0] == target and _KNOWLEDGE_CACHE[1] == mtime:
            return _KNOWLEDGE_CACHE[2]
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _KNOWLEDGE_CACHE = (target, mtime, data)
            return data
    except (OSError, ValueError):
        return {}
    return {}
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


def _role_buckets(hero_roles: list[str] | None, hero_id: str | None = None) -> list[str]:
    """将英雄官方 roles 映射到 item_knowledge.json 的出装分桶（严格匹配英雄属性，区分法系刺客与物理刺客、轻装战士与纯坦克）。"""
    from .team_comp import is_true_frontline

    rset = set(hero_roles or ())
    out: list[str] = []
    if is_true_frontline(hero_roles, hero_id):
        out.append("tank")
    if "mage" in rset and "marksman" not in rset:
        out.append("ap")
    if "fighter" in rset and "marksman" not in rset and "mage" not in rset:
        out.append("fighter")
    if "marksman" in rset or ((rset & {"assassin", "fighter"}) and "mage" not in rset):
        out.append("ad")
    if ("support" in rset and not (rset & {"marksman", "assassin", "fighter"})) and "ap" not in out:
        out.append("ap")
    if "mage" in rset and "ap" not in out:
        out.append("ap")
    if "fighter" in rset and "fighter" not in out:
        out.append("fighter")
    if "support" in rset:
        out.append("support")
    return out or ["ad", "ap", "fighter", "tank"]


def _scenario_triggers_from_knowledge(knowledge: dict | None) -> dict[str, dict]:
    if not isinstance(knowledge, dict):
        return {}
    sc = knowledge.get("counter_scenarios")
    return sc if isinstance(sc, dict) else {}


def _extract_ids(seq, *keys: str) -> set[str]:
    """兼容纯字符串 ID 列表与 item_knowledge.json 编译后的富对象列表（如 {'item_id': ...} / {'id': ...}）。"""
    out: set[str] = set()
    for x in seq or ():
        if isinstance(x, dict):
            val = None
            for k in keys:
                if x.get(k):
                    val = x[k]
                    break
            if val:
                out.add(str(val))
        elif x:
            out.add(str(x))
    return out


def _trap_item_ids(knowledge: dict | None) -> set[str]:
    if not isinstance(knowledge, dict):
        return set()
    out = _extract_ids(knowledge.get("trap_items"), "item_id", "id")
    for sc in _scenario_triggers_from_knowledge(knowledge).values():
        if isinstance(sc, dict):
            out |= _extract_ids(sc.get("avoid_early_complete"), "item_id", "id")
    return out


# 单个即构成巨量回血威胁的核心英雄（大乱斗中只要敌方有其中任意 1 个，即值得开局提醒对应重伤）
SOLO_HIGH_HEAL_ENEMIES: frozenset[str] = frozenset({
    "16",   # 索拉卡
    "36",   # 蒙多医生
    "8",    # 弗拉基米尔
    "266",  # 亚托克斯（剑魔）
    "50",   # 斯维因
    "517",  # 塞拉斯
    "19",   # 沃里克
    "233",  # 贝蕾亚
    "154",  # 扎克
})


def _detect_enemy_scenarios(
    heroes: list[dict],
    knowledge: dict | None,
    *,
    ap_w: int,
    ad_w: int,
    tank_w: int,
    fed_ad: list[dict],
    fed_ap: list[dict],
    global_shield: bool = False,
) -> tuple[list[dict], list[str], list[str], list[dict]]:
    """结合 item_knowledge.json 识别敌方开局/局中触发的针对场景与局中优势英雄。"""
    scenarios_cfg = _scenario_triggers_from_knowledge(knowledge)
    heal_cfg = scenarios_cfg.get("anti_heal") or {}
    shield_cfg = scenarios_cfg.get("anti_shield") or {}
    hp_cfg = scenarios_cfg.get("anti_hp_tank") or {}
    crit_cfg = scenarios_cfg.get("anti_crit_as") or {}
    ap_cfg = scenarios_cfg.get("anti_ap_burst_poke") or {}
    ad_cfg = scenarios_cfg.get("anti_ad_burst_cc") or {}

    heal_enemy_set = _extract_ids(heal_cfg.get("trigger_enemies"), "hero_id", "id")
    heal_item_set = _extract_ids(heal_cfg.get("trigger_items"), "item_id", "id")
    heal_aug_set = _extract_ids(heal_cfg.get("trigger_augments"), "id", "augment_id")

    shield_enemy_set = _extract_ids(shield_cfg.get("trigger_enemies"), "hero_id", "id")
    shield_item_set = _extract_ids(shield_cfg.get("trigger_items"), "item_id", "id")
    shield_aug_set = _extract_ids(shield_cfg.get("trigger_augments"), "id", "augment_id")

    hp_enemy_set = _extract_ids(hp_cfg.get("trigger_enemies"), "hero_id", "id")
    hp_item_set = _extract_ids(hp_cfg.get("trigger_items"), "item_id", "id")
    hp_aug_set = _extract_ids(hp_cfg.get("trigger_augments"), "id", "augment_id")

    crit_item_set = _extract_ids(crit_cfg.get("trigger_items"), "item_id", "id")
    crit_aug_set = _extract_ids(crit_cfg.get("trigger_augments"), "id", "augment_id")

    ap_item_set = _extract_ids(ap_cfg.get("trigger_items"), "item_id", "id")
    ap_aug_set = _extract_ids(ap_cfg.get("trigger_augments"), "id", "augment_id")

    ad_item_set = _extract_ids(ad_cfg.get("trigger_items"), "item_id", "id")
    ad_aug_set = _extract_ids(ad_cfg.get("trigger_augments"), "id", "augment_id")

    heal_heroes: list[str] = []
    shield_heroes: list[str] = []
    hp_heroes: list[str] = []
    crit_heroes: list[str] = []
    ap_burst_heroes: list[str] = []
    ad_burst_heroes: list[str] = []
    heal_mid_hit = False
    shield_mid_hit = False
    hp_mid_hit = False
    advantage_heroes: list[dict] = []

    for h in heroes:
        hid = str(h["hero_id"])
        name = str(h.get("name") or hid)
        items = {str(x) for x in (h.get("items") or ())}
        augs = {str(x) for x in (h.get("augments") or ())}
        fed = bool(h.get("fed"))
        hero_scenarios: list[str] = []

        # 特殊 AP 巨量回血出装变体（如 AP 赵信 5、AP 沃利贝尔 106）在出 AP 装时回复量极高，直接纳入高回复触发
        ap_heal_variant = hid in ("5", "106") and h.get("item_bias") == "ap"
        if hid in heal_enemy_set or ap_heal_variant or (items & heal_item_set) or (augs & heal_aug_set):
            heal_heroes.append(f"AP{name}" if ap_heal_variant else name)
            hero_scenarios.append("anti_heal")
            if ap_heal_variant or hid in SOLO_HIGH_HEAL_ENEMIES or (items & heal_item_set) or (augs & heal_aug_set) or (fed and hid in heal_enemy_set):
                heal_mid_hit = True
        if hid in shield_enemy_set or (items & shield_item_set) or (augs & shield_aug_set):
            shield_heroes.append(name)
            hero_scenarios.append("anti_shield")
            if (items & shield_item_set) or (augs & shield_aug_set) or (fed and hid in shield_enemy_set):
                shield_mid_hit = True
        if hid in hp_enemy_set or (items & hp_item_set) or (augs & hp_aug_set):
            hp_heroes.append(name)
            hero_scenarios.append("anti_hp_tank")
            if (items & hp_item_set) or (augs & hp_aug_set):
                hp_mid_hit = True
        if (items & crit_item_set) or (augs & crit_aug_set):
            crit_heroes.append(name)
            hero_scenarios.append("anti_crit_as")
        if (fed and h.get("item_bias") == "ap") or (items & ap_item_set) or (augs & ap_aug_set):
            if fed or len(items & ap_item_set) >= 2 or (augs & ap_aug_set):
                ap_burst_heroes.append(name)
                hero_scenarios.append("anti_ap_burst_poke")
        if (fed and h.get("item_bias") == "ad") or (items & ad_item_set) or (augs & ad_aug_set):
            if fed or len(items & ad_item_set) >= 2 or (augs & ad_aug_set):
                ad_burst_heroes.append(name)
                hero_scenarios.append("anti_ad_burst_cc")

        if fed or (len(items) >= 2 and hero_scenarios) or augs:
            kda_val = h.get("kda")
            kda_str = "/".join(str(x) for x in kda_val) if isinstance(kda_val, (list, tuple)) and len(kda_val) == 3 else ""
            advantage_heroes.append({
                "hero_id": hid,
                "name": name,
                "kda": kda_str,
                "fed": fed,
                "threat_score": float(h.get("threat_score") or 0.0),
                "item_bias": h.get("item_bias"),
                "items": list(h.get("items") or ()),
                "augments": list(h.get("augments") or ()),
                "scenarios": hero_scenarios,
            })

    advantage_heroes.sort(key=lambda x: (-int(x["fed"]), -x["threat_score"], -len(x["items"])))

    triggered: list[dict] = []

    def _add_scenario(sid: str, matched_names: list[str], stage: str) -> None:
        cfg = scenarios_cfg.get(sid)
        if not isinstance(cfg, dict):
            return
        triggered.append({
            "scenario_id": sid,
            "label": cfg.get("label") or sid,
            "priority": int(cfg.get("priority") or 50),
            "stage": stage,
            "heroes": matched_names[:4],
            "advice": cfg.get("advice") or "",
            "prefer_component_first": bool(cfg.get("prefer_component_first")),
            "avoid_early_complete": sorted(_extract_ids(cfg.get("avoid_early_complete"), "item_id", "id")),
        })

    if global_shield:
        shield_heroes.insert(0, "全局护盾海克斯")
        shield_mid_hit = True
    if len(heal_heroes) >= 2 or heal_mid_hit:
        _add_scenario("anti_heal", heal_heroes, "midgame" if heal_mid_hit else "opening")
    if len(shield_heroes) >= 2 or shield_mid_hit:
        _add_scenario("anti_shield", shield_heroes, "midgame" if shield_mid_hit else "opening")
    if tank_w >= 2 or len(hp_heroes) >= 2 or hp_mid_hit:
        _add_scenario("anti_hp_tank", hp_heroes or [h["name"] for h in heroes if "tank" in (h.get("roles") or ())], "midgame" if hp_mid_hit else "opening")
    if crit_heroes:
        _add_scenario("anti_crit_as", crit_heroes, "midgame")
    if fed_ap or ap_w >= 3 or ap_burst_heroes:
        names = [x["name"] for x in fed_ap] or ap_burst_heroes or [h["name"] for h in heroes if "mage" in (h.get("roles") or ())]
        _add_scenario("anti_ap_burst_poke", names, "midgame" if (fed_ap or ap_burst_heroes) else "opening")
    if fed_ad or ad_w >= 3 or ad_burst_heroes:
        names = [x["name"] for x in fed_ad] or ad_burst_heroes or [h["name"] for h in heroes if set(h.get("roles") or ()) & {"marksman", "assassin", "fighter"}]
        _add_scenario("anti_ad_burst_cc", names, "midgame" if (fed_ad or ad_burst_heroes) else "opening")

    triggered.sort(key=lambda x: (-int(x["stage"] == "midgame"), -x["priority"]))
    return triggered, heal_heroes, shield_heroes, advantage_heroes


def enemy_profile(
    store,
    enemy_ids: list[str] | None,
    source: str = "manual",
    *,
    scoreboard: dict | None = None,
    slot_entries: list[dict] | None = None,
    confirmed: bool = True,
    knowledge: dict | None = None,
    global_shield: bool = False,
) -> dict | None:
    """将最多 5 个敌方英雄整理为定位画像与伤害/坦度占比；结合知识库与记分板叠加开局/局中针对场景。"""
    if not enemy_ids and not slot_entries:
        return None
    sb_by_hero: dict[str, dict] = {}
    if isinstance(scoreboard, dict):
        for r in scoreboard.get("enemies") or ():
            if isinstance(r, dict) and r.get("hero_id"):
                sb_by_hero[str(r["hero_id"])] = r
    ds = getattr(store, "dataset", None)
    item_meta = ds.optional_table("item_metadata.json") if ds is not None and hasattr(ds, "optional_table") else {}
    kb = knowledge if isinstance(knowledge, dict) else load_item_knowledge()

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
        augs = [str(a) for a in (sb_row.get("augments") or ()) if a]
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
            "augments": augs,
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

    from .team_comp import is_true_frontline

    for h in heroes:
        rset = set(h["roles"])
        for r in rset:
            if r in counts:
                counts[r] += 1
        bias = h.get("item_bias")
        is_ap = (bias == "ap") or (bias is None and "mage" in rset)
        is_ad = (bias == "ad") or (bias is None and (bool(rset & {"marksman", "assassin"}) or ("fighter" in rset and "mage" not in rset)))
        is_tank = (bias == "tank") or is_true_frontline(h["roles"], h["hero_id"])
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

    triggered_scenarios, heal_heroes, shield_heroes, advantage_heroes = _detect_enemy_scenarios(
        heroes,
        kb,
        ap_w=ap_w,
        ad_w=ad_w,
        tank_w=tank_w,
        fed_ad=fed_ad,
        fed_ap=fed_ap,
        global_shield=global_shield,
    )
    heal_w = len(heal_heroes)
    shield_w = len(shield_heroes)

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
    if heal_w >= 2 or any(s["scenario_id"] == "anti_heal" for s in triggered_scenarios):
        tags.append("高回复/吸血")
    if shield_w >= 2 or any(s["scenario_id"] == "anti_shield" for s in triggered_scenarios):
        tags.append("厚护盾")
    if sup_w >= 2 and "高回复/吸血" not in tags and "厚护盾" not in tags:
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
            "heal_count": heal_w,
            "shield_count": shield_w,
            "ap_heroes": ap_heroes,
            "ad_heroes": ad_heroes,
            "tank_heroes": tank_heroes,
            "heal_heroes": heal_heroes,
            "shield_heroes": shield_heroes,
            "fed_ad_threats": fed_ad,
            "fed_ap_threats": fed_ap,
            "advantage_heroes": advantage_heroes,
            "triggered_scenarios": triggered_scenarios,
            "ratios": {
                "ap": round(ap_w / total_w, 3),
                "ad": round(ad_w / total_w, 3),
                "tank": round(tank_w / total_w, 3),
                "support": round(sup_w / total_w, 3),
            },
            "tags": tags,
        },
    }


def analyze_matchup_opening(
    store,
    ally_ids: list[str] | None,
    enemy_ids: list[str] | None,
    *,
    enemies_profile: dict | None = None,
    scoreboard: dict | None = None,
    knowledge: dict | None = None,
) -> dict | None:
    """阶段一/二双边阵容与局中实时态势分析（读取加载页或 Tab 记分板双方英雄、装备与 KDA，对比伤害构成、前排厚度与优势核心）。"""
    kb = knowledge if isinstance(knowledge, dict) else load_item_knowledge()
    e_prof_obj = enemies_profile if isinstance(enemies_profile, dict) else enemy_profile(store, enemy_ids, source="loading_ocr", knowledge=kb)
    if not e_prof_obj:
        return None
    e_prof = e_prof_obj.get("profile") or {}
    a_prof_obj = enemy_profile(store, ally_ids, source="loading_ocr", knowledge=kb) if ally_ids else None
    a_prof = (a_prof_obj or {}).get("profile") or {}
    heroes_map = getattr(store, "heroes", None) or {}

    def _side_role_text(prof: dict) -> str:
        if not prof:
            return ""
        bits: list[str] = []
        if prof.get("tank_count"):
            bits.append(f"{int(prof['tank_count'])}前排")
        else:
            bits.append("0前排")
        if prof.get("ad_count"):
            bits.append(f"{int(prof['ad_count'])}物")
        if prof.get("ap_count"):
            bits.append(f"{int(prof['ap_count'])}法")
        return "·".join(bits)

    live_updated = bool(isinstance(scoreboard, dict) and scoreboard.get("source") == "scoreboard_ocr")
    ally_advantage: list[dict] = []
    if isinstance(scoreboard, dict):
        for row in scoreboard.get("allies") or ():
            if not isinstance(row, dict) or not row.get("hero_id"):
                continue
            hid = str(row["hero_id"])
            h = heroes_map.get(hid) or {}
            kda_vals = row.get("kda")
            kda_txt = f"{kda_vals[0]}/{kda_vals[1]}/{kda_vals[2]}" if isinstance(kda_vals, list) and len(kda_vals) == 3 else ""
            t_score = float(row.get("threat_score") or 0.0)
            fed = bool(row.get("fed"))
            if fed or t_score >= 4.0:
                ally_advantage.append({
                    "hero_id": hid,
                    "name": h.get("name") or hid,
                    "kda": kda_txt,
                    "threat_score": round(t_score, 2),
                    "fed": fed,
                    "items_count": len(row.get("items") or ()),
                })
        ally_advantage.sort(key=lambda x: (-1 if x["fed"] else 0, -x["threat_score"]))
    enemy_advantage = list(e_prof.get("advantage_heroes") or ())

    key_threats: list[str] = []
    if enemy_advantage and enemy_advantage[0].get("fed"):
        e0 = enemy_advantage[0]
        kda_p = f"({e0['kda']})" if e0.get("kda") else ""
        key_threats.append(f"敌方核心 {e0['name']}{kda_p} 发育领先，优先针对其伤害补防装")
    for sc in (e_prof.get("triggered_scenarios") or [])[:3]:
        names = "、".join((sc.get("heroes") or [])[:3])
        prefix = f"{sc['label']}（{names}）" if names else sc["label"]
        if sc.get("advice"):
            key_threats.append(f"{prefix}：{sc['advice']}")
        else:
            key_threats.append(prefix)

    team_notes: list[str] = []
    if a_prof:
        a_ap, a_ad, a_tank = int(a_prof.get("ap_count") or 0), int(a_prof.get("ad_count") or 0), int(a_prof.get("tank_count") or 0)
        e_ap, e_ad, e_tank = int(e_prof.get("ap_count") or 0), int(e_prof.get("ad_count") or 0), int(e_prof.get("tank_count") or 0)
        if a_ap >= 4 and a_ad <= 1:
            team_notes.append("我方偏纯法伤，敌方大概率堆魔抗，法核第 2–3 件提前规划百分比法穿")
        elif a_ad >= 4 and a_ap <= 1:
            team_notes.append("我方偏纯物理，敌方前排易叠护甲，物理位需尽早补穿甲/黑切")
        if a_tank == 0 and (e_ad >= 3 or e_ap >= 3):
            team_notes.append("我方缺少纯前排，面对敌方高爆发/消耗时输出位更需保命装（饮魔刀/金身/死舞）")
        elif a_tank >= 2 and e_tank == 0:
            team_notes.append("我方双前排压制力强，拖到中后期团战占优，前排优先性价比双抗成装")
        if e_tank >= 2 and a_tank == 0:
            team_notes.append("敌方多前排且我方缺肉，打团避免硬拼，优先百分比伤害（面具/破败）与风筝")
    if ally_advantage and ally_advantage[0].get("fed"):
        a0 = ally_advantage[0]
        kda_p = f"({a0['kda']})" if a0.get("kda") else ""
        team_notes.append(f"我方 {a0['name']}{kda_p} 发育领先，团战围绕保核与控场打")

    summary_parts: list[str] = []
    if key_threats:
        summary_parts.append(key_threats[0])
    if team_notes:
        summary_parts.append(team_notes[0])
    summary_line = "；".join(summary_parts) if summary_parts else "双方伤害与前排构成较均衡，按常规高性价比核心顺序出装即可"

    ally_heroes = (a_prof_obj or {}).get("heroes") or []
    enemy_heroes = e_prof_obj.get("heroes") or []

    return {
        "source": "rule",
        "disclaimer": RULE_DISCLAIMER,
        "live_updated": live_updated,
        "ally_count": len(ally_heroes),
        "enemy_count": len(enemy_heroes),
        "ally_names": [h.get("name") or str(h["hero_id"]) for h in ally_heroes[:5]],
        "enemy_names": [h.get("name") or str(h["hero_id"]) for h in enemy_heroes[:5]],
        "ally_role_text": _side_role_text(a_prof),
        "enemy_role_text": _side_role_text(e_prof),
        "ally_advantage": ally_advantage[:2],
        "enemy_advantage": enemy_advantage[:2],
        "ally_summary": {
            "ap_count": int(a_prof.get("ap_count") or 0),
            "ad_count": int(a_prof.get("ad_count") or 0),
            "tank_count": int(a_prof.get("tank_count") or 0),
            "heal_count": int(a_prof.get("heal_count") or 0),
            "shield_count": int(a_prof.get("shield_count") or 0),
            "tags": list(a_prof.get("tags") or ()),
        } if a_prof else None,
        "enemy_summary": {
            "ap_count": int(e_prof.get("ap_count") or 0),
            "ad_count": int(e_prof.get("ad_count") or 0),
            "tank_count": int(e_prof.get("tank_count") or 0),
            "heal_count": int(e_prof.get("heal_count") or 0),
            "shield_count": int(e_prof.get("shield_count") or 0),
            "tags": list(e_prof.get("tags") or ()),
        },
        "key_threats": key_threats,
        "team_notes": team_notes,
        "summary_line": summary_line,
    }


def _hero_damage_bias(hero_roles: list[str]) -> str:
    rset = set(hero_roles or [])
    if "mage" in rset and not (rset & {"marksman", "fighter"}):
        return "ap"
    if rset & {"marksman", "fighter", "assassin"} and "mage" not in rset:
        return "ad"
    return "both"


def _scenario_preferred_items(
    knowledge: dict | None,
    scenario_id: str,
    hero_roles: list[str] | None,
    hero_id: str | None = None,
) -> tuple[list[str], list[dict]]:
    """从出装知识库读取某针对场景在当前英雄定位下的优先成装 ID 与 800g 小件建议。"""
    sc = _scenario_triggers_from_knowledge(knowledge).get(scenario_id)
    if not isinstance(sc, dict):
        return [], []
    by_role = sc.get("items_by_role") or {}
    buckets = _role_buckets(hero_roles, hero_id)
    preferred_complete: list[str] = []
    component_tips: list[dict] = []
    seen_c: set[str] = set()
    seen_comp: set[str] = set()
    for b in buckets:
        bucket_had_complete = False
        for entry in by_role.get(b) or ():
            if not isinstance(entry, dict) or not entry.get("item_id"):
                continue
            iid = str(entry["item_id"])
            stage = entry.get("stage") or "complete"
            if stage == "component":
                if iid not in seen_comp:
                    seen_comp.add(iid)
                    component_tips.append({
                        "item_id": iid,
                        "name": entry.get("name") or iid,
                        "price": entry.get("price"),
                        "note": entry.get("note") or "",
                        "scenario_id": scenario_id,
                    })
            else:
                bucket_had_complete = True
                if iid not in seen_c:
                    seen_c.add(iid)
                    preferred_complete.append(iid)
        # 专精反制场景（重伤/破盾）一旦命中主定位分桶（如战士→链锯剑，射手→凡性），不混入次分桶成装
        if bucket_had_complete and scenario_id in ("anti_heal", "anti_shield"):
            break
    return preferred_complete, component_tips


def recommend_counter_tips(
    enemies: dict | None,
    *,
    hero_roles: list[str] | None = None,
    owned_items: set[str] | None = None,
    knowledge: dict | None = None,
) -> list[dict]:
    """返回基于独立出装知识库的战术提示（如 800g 重伤小件优先、避开低性价比重伤大件、破盾巨蛇之牙提示）。"""
    if not enemies or enemies.get("confirmed") is False:
        return []
    kb = knowledge if isinstance(knowledge, dict) else load_item_knowledge()
    prof = enemies.get("profile") or {}
    owned = {str(x) for x in (owned_items or ())}
    tips: list[dict] = []
    for sc in (prof.get("triggered_scenarios") or [])[:3]:
        sid = str(sc.get("scenario_id") or "")
        pref_complete, comp_tips = _scenario_preferred_items(kb, sid, hero_roles)
        # 仅当玩家尚未买对应小件/成装时提示
        unowned_comps = [c for c in comp_tips if c["item_id"] not in owned]
        avoid_ids = [str(x) for x in (sc.get("avoid_early_complete") or ())]
        if sc.get("prefer_component_first") and unowned_comps:
            top_c = unowned_comps[0]
            price_str = f"{top_c['price']}g " if top_c.get("price") else ""
            tips.append({
                "scenario_id": sid,
                "label": sc.get("label") or sid,
                "stage": sc.get("stage") or "opening",
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "item_id": top_c["item_id"],
                "item_name": top_c["name"],
                "price": top_c.get("price"),
                "avoid_early_complete": avoid_ids,
                "text": f"{sc.get('label', '')}：优先先出 {price_str}{top_c['name']}（{top_c.get('note') or '性价比最高'}），后期格子紧再合成大件",
            })
        elif sid == "anti_shield" and pref_complete and pref_complete[0] not in owned:
            sc_cfg = _scenario_triggers_from_knowledge(kb).get(sid) or {}
            tips.append({
                "scenario_id": sid,
                "label": sc.get("label") or sid,
                "stage": sc.get("stage") or "opening",
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "item_id": pref_complete[0],
                "item_name": None,
                "avoid_early_complete": [],
                "text": sc_cfg.get("advice") or "敌方护盾偏厚，注意优先破盾/穿透装",
            })
    return tips


# 强绑定特定核心装备的任务/联动海克斯：拿到后无论英雄常规选取率如何，均优先将对应装备提权为首选
DIRECT_AUGMENT_ITEMS: dict[str, tuple[str, str, str]] = {
    "1152": ("3084", "心之钢", "钢化你心：强绑定核心装，优先出心之钢"),
}


def recommend_augment_synergy_items(
    shop_stats: dict | None,
    picked_augments: list[str] | set[str] | None,
    *,
    owned_items: set[str] | None = None,
    skipped_items: set[str] | None = None,
    knowledge: dict | None = None,
    limit: int = 2,
) -> list[dict]:
    """根据已选海克斯 + 独立出装知识库，筛选该英雄常出池中与当前流派高联动的成装。"""
    if not shop_stats or not picked_augments:
        return []
    kb = knowledge if isinstance(knowledge, dict) else load_item_knowledge()
    syn_cfg = kb.get("augment_synergies") if isinstance(kb, dict) else None
    if not isinstance(syn_cfg, dict):
        syn_cfg = {}
    picked = {str(a) for a in picked_augments if a}
    owned = {str(x) for x in (owned_items or ())}
    skipped = {str(x) for x in (skipped_items or ())}
    excluded = owned | skipped
    all_by_id = {str(it["item_id"]): it for it in (shop_stats.get("items") or ()) if it.get("item_id")}
    by_id = {
        str(it["item_id"]): it
        for it in (shop_stats.get("items") or ())
        if not it.get("low_sample")
        and (it.get("pick") or 0) >= MIN_PICK
        and str(it.get("item_id") or "") not in excluded
        and str(it.get("item_id") or "") not in NON_SHOP_ITEMS
        and it.get("category") == "complete_equipment"
    }
    out: list[dict] = []
    seen: set[str] = set()
    # 1) 强绑定装备海克斯（如 1152 钢化你心 -> 3084 心之钢）：不受英雄基础选取率限制，直接排在最前
    for aug_id, (iid, fallback_name, reason) in DIRECT_AUGMENT_ITEMS.items():
        if aug_id not in picked or iid in excluded or iid in seen:
            continue
        it = all_by_id.get(iid) or {}
        seen.add(iid)
        out.append({
            "item_id": iid,
            "name": it.get("name") or fallback_name,
            "icon": it.get("icon"),
            "source": "rule",
            "disclaimer": RULE_DISCLAIMER,
            "rule_id": f"augment_direct_{aug_id}",
            "rule_reason": reason,
            "priority_override": True,
            "base_pick": it.get("pick"),
            "base_win": it.get("win"),
            "base_games": it.get("games"),
            "low_sample": False,
        })
        if len(out) >= limit:
            return out

    # 1.5) 装备池升级海克斯（如 1996 升级：耀光 -> 按英雄自身出装选取率×胜率从耀光成装池挑出最适配 1 件）
    pool_cfg = kb.get("item_pool_synergies") if isinstance(kb, dict) else None
    if isinstance(pool_cfg, dict):
        for aug_id, cfg in pool_cfg.items():
            if not isinstance(cfg, dict) or str(aug_id) not in picked:
                continue
            pool_entries = [
                p for p in (cfg.get("pool_items") or ())
                if isinstance(p, dict) and p.get("item_id")
            ]
            if not pool_entries:
                continue
            pool_ids = {str(p["item_id"]) for p in pool_entries}
            # 已经出了池中任意一件对应成装，就不再重复催促
            if owned & pool_ids:
                continue
            candidates = [
                (idx, p, all_by_id.get(str(p["item_id"])) or {})
                for idx, p in enumerate(pool_entries)
                if str(p["item_id"]) not in excluded and str(p["item_id"]) not in seen
            ]
            if not candidates:
                continue
            candidates.sort(
                key=lambda item: (
                    1 if (item[2].get("pick") or 0) > 0 else 0,
                    float(item[2].get("pick") or 0.0) * max(0.3, float(item[2].get("win") or 0.5)),
                    float(item[2].get("win") or 0.0),
                    -item[0],
                ),
                reverse=True,
            )
            _, best_p, best_it = candidates[0]
            iid = str(best_p["item_id"])
            label = str(cfg.get("label") or cfg.get("augment_name") or "海克斯联动")
            note = str(cfg.get("note") or "与已选升级海克斯联动")
            seen.add(iid)
            out.append({
                "item_id": iid,
                "name": best_it.get("name") or best_p.get("name") or iid,
                "icon": best_it.get("icon"),
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "rule_id": f"augment_pool_{aug_id}",
                "badge_label": label,
                "rule_reason": f"{label}：{note}",
                "priority_override": bool(cfg.get("priority_override", True)),
                "base_pick": best_it.get("pick"),
                "base_win": best_it.get("win"),
                "base_games": best_it.get("games"),
                "low_sample": False,
            })
            if len(out) >= limit:
                return out

    # 2) 流派联动海克斯：从英雄自身常出成装池中匹配对应流派提示（默认不劫持主推荐顺位，避免覆盖常规核心或针对装）
    for syn_id, cfg in syn_cfg.items():
        if not isinstance(cfg, dict):
            continue
        aug_ids = _extract_ids(cfg.get("augments") or cfg.get("augment_ids"), "id", "augment_id")
        if not (picked & aug_ids):
            continue
        for b_item in cfg.get("boost_items") or ():
            iid = str(b_item["item_id"] if isinstance(b_item, dict) else b_item)
            if iid in seen or iid not in by_id:
                continue
            it = by_id[iid]
            seen.add(iid)
            out.append({
                "item_id": iid,
                "name": it.get("name") or iid,
                "icon": it.get("icon"),
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "rule_id": f"augment_synergy_{syn_id}",
                "rule_reason": f"{cfg.get('label') or syn_id}：{cfg.get('note') or '与已选海克斯高联动'}",
                "priority_override": bool(cfg.get("priority_override", False)),
                "base_pick": it.get("pick"),
                "base_win": it.get("win"),
                "base_games": it.get("games"),
                "low_sample": False,
            })
            if len(out) >= limit:
                return out
    return out


def recommend_rule_items(
    shop_stats: dict | None,
    enemies: dict | None,
    *,
    hero_roles: list[str] | None = None,
    hero_id: str | None = None,
    owned_items: set[str] | None = None,
    knowledge: dict | None = None,
    global_shield: bool = False,
    limit: int = 3,
) -> list[dict]:
    """根据敌方阵容画像与独立出装知识库，按英雄自身定位筛出针对性规则建议（仅消费已确认敌方集合）。"""
    if not shop_stats or (not enemies and not global_shield):
        return []
    if enemies and enemies.get("confirmed") is False and not global_shield:
        return []
    kb = knowledge if isinstance(knowledge, dict) else load_item_knowledge()
    trap_ids = _trap_item_ids(kb)
    prof = (enemies or {}).get("profile") or {}
    items = shop_stats.get("items") or []
    all_by_id = {str(it["item_id"]): it for it in items if it.get("item_id")}
    owned = {str(x) for x in (owned_items or ())}
    eff_hid = hero_id or str(shop_stats.get("hero_id") or "")
    bias = _hero_damage_bias(hero_roles or [])

    # (rule_id, scenario_id, target_types, reason)
    rules: list[tuple[str, str | None, tuple[str, ...], str]] = []
    fed_ad = prof.get("fed_ad_threats") or []
    fed_ap = prof.get("fed_ap_threats") or []
    triggered = {str(s.get("scenario_id")): s for s in (prof.get("triggered_scenarios") or ()) if isinstance(s, dict)}

    if fed_ad:
        top = fed_ad[0]
        kda_part = f"({top['kda']})" if top.get("kda") else ""
        rules.append((
            "enemy_fed_ad",
            "anti_ad_burst_cc",
            ("Armor",),
            f"敌方物理核心 {top['name']}{kda_part} 发育领先，建议提前补护甲/保命",
        ))
    if fed_ap:
        top = fed_ap[0]
        kda_part = f"({top['kda']})" if top.get("kda") else ""
        rules.append((
            "enemy_fed_ap",
            "anti_ap_burst_poke",
            ("SpellBlock", "MagicResist"),
            f"敌方法系核心 {top['name']}{kda_part} 发育领先，建议提前补魔抗",
        ))
    if "anti_crit_as" in triggered and not fed_ad:
        names = "、".join((triggered["anti_crit_as"].get("heroes") or [])[:3])
        rules.append((
            "enemy_crit_as",
            "anti_crit_as",
            ("Armor",),
            f"敌方暴击/攻速核心（{names}）成型，建议优先冰心/兰顿/死舞限制输出",
        ))
    if "anti_shield" in triggered or global_shield:
        sh_heroes = list((triggered.get("anti_shield") or {}).get("heroes") or ())
        if global_shield and "全局护盾海克斯" not in sh_heroes:
            sh_heroes.insert(0, "全局护盾海克斯")
        names = "、".join(sh_heroes[:3]) or "厚护盾"
        shield_types = ("ArmorPenetration", "Damage") if bias == "ad" else ("MagicPenetration", "SpellDamage")
        rules.append((
            "enemy_shield_heavy",
            "anti_shield",
            shield_types,
            f"敌方护盾偏厚（{names}），建议优先破盾/穿透装（物理/战士位首选巨蛇之牙）",
        ))
    if "anti_heal" in triggered:
        names = "、".join((triggered["anti_heal"].get("heroes") or [])[:3])
        heal_types = ("ArmorPenetration", "Armor", "SpellDamage")
        rules.append((
            "enemy_heal_heavy",
            "anti_heal",
            heal_types,
            f"敌方高回复/吸血（{names}），前中期先卡 800g 重伤小件，后期再合高性价比重伤成装",
        ))
    if prof.get("ap_count", 0) >= 3 and not fed_ap:
        names = "、".join((prof.get("ap_heroes") or [])[:4])
        rules.append((
            "enemy_ap_heavy",
            "anti_ap_burst_poke",
            ("SpellBlock", "MagicResist"),
            f"敌方法师定位 {prof['ap_count']} 人（{names}），建议在常出装备中提前考虑魔抗",
        ))
    if prof.get("ad_count", 0) >= 3 and not fed_ad:
        names = "、".join((prof.get("ad_heroes") or [])[:4])
        rules.append((
            "enemy_ad_heavy",
            "anti_ad_burst_cc",
            ("Armor",),
            f"敌方物理输出 {prof['ad_count']} 人（{names}），建议在常出装备中提前考虑护甲/保命",
        ))
    if prof.get("tank_count", 0) >= 2 or (triggered.get("anti_hp_tank") or {}).get("stage") == "midgame":
        names = "、".join((prof.get("tank_heroes") or (triggered.get("anti_hp_tank") or {}).get("heroes") or [])[:4])
        pen_types = (
            ("MagicPenetration",) if bias == "ap"
            else ("ArmorPenetration",) if bias == "ad"
            else ("MagicPenetration", "ArmorPenetration")
        )
        rules.append((
            "enemy_tank_heavy",
            "anti_hp_tank",
            pen_types,
            f"敌方高坦度/血量前排（{names}），建议提前补出百分比伤害或穿透装备",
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
    for rule_id, scenario_id, target_types, reason in rules:
        pref_ids, comp_tips = _scenario_preferred_items(kb, scenario_id, hero_roles, eff_hid) if scenario_id else ([], [])
        pref_rank = {iid: idx for idx, iid in enumerate(pref_ids)}
        avoid_set = set((triggered.get(scenario_id or "") or {}).get("avoid_early_complete") or ()) | trap_ids

        # 对知识库明确指定的专精反制场景（破盾巨蛇之牙、四定位属性重伤成装），严格匹配对应定位白名单；
        # 即使该英雄常规选取率低于 MIN_PICK，也确保对应定位专属针对装能正常推荐，避免漏推巨蛇之牙或战士链锯剑
        strict_kb_only = rule_id in ("enemy_shield_heavy", "enemy_heal_heavy")
        matches: list[dict] = []
        for it in eligible:
            iid = str(it["item_id"])
            if iid in seen_ids:
                continue
            if strict_kb_only:
                if iid in pref_rank:
                    matches.append(it)
            else:
                if any(t in (it.get("types") or []) for t in target_types):
                    matches.append(it)

        if strict_kb_only and not matches and pref_ids:
            sc_cfg = _scenario_triggers_from_knowledge(kb).get(scenario_id or "") or {}
            by_role_cfg = sc_cfg.get("items_by_role") or {}
            kb_item_meta: dict[str, dict] = {}
            for entries in by_role_cfg.values():
                for e in entries or ():
                    if isinstance(e, dict) and e.get("item_id"):
                        kb_item_meta[str(e["item_id"])] = e
            for pid in pref_ids:
                if pid in owned or pid in seen_ids or pid in NON_SHOP_ITEMS:
                    continue
                base_it = all_by_id.get(pid)
                if base_it is not None:
                    matches.append(base_it)
                else:
                    km = kb_item_meta.get(pid) or {}
                    matches.append({
                        "item_id": pid,
                        "name": km.get("name") or pid,
                        "icon": km.get("icon"),
                        "category": "complete_equipment",
                        "types": list(target_types),
                        "pick": None,
                        "win": None,
                        "games": None,
                        "low_sample": False,
                    })
                break

        # 排序：非陷阱装优先 → 知识库推荐针对装优先 → 该英雄自身胜率 → 持有率
        matches.sort(
            key=lambda x: (
                0 if strict_kb_only else (1 if str(x["item_id"]) in avoid_set else 0),
                0 if str(x["item_id"]) in pref_rank else 1,
                pref_rank.get(str(x["item_id"]), 99),
                -(x.get("win") or 0.0),
                -(x.get("pick") or 0.0),
            )
        )
        comp_tip_text = None
        if comp_tips:
            unowned_c = [c for c in comp_tips if c["item_id"] not in owned]
            if unowned_c:
                c0 = unowned_c[0]
                p_txt = f"{c0['price']}g " if c0.get("price") else ""
                comp_tip_text = f"前中期先买 {p_txt}{c0['name']}（{c0.get('note') or '性价比最高'}）"

        # 专精反制场景（破盾/重伤）每条只取该定位最匹配 1 件，避免一次塞多件混杂
        per_rule_cap = 1 if strict_kb_only else 2
        for it in matches[:per_rule_cap]:
            iid = str(it["item_id"])
            seen_ids.add(iid)
            matched_types = [t for t in (it.get("types") or []) if t in target_types]
            if not matched_types and target_types:
                matched_types = [target_types[0]]
            picked.append({
                "item_id": iid,
                "name": it.get("name") or iid,
                "icon": it.get("icon"),
                "source": "rule",
                "disclaimer": RULE_DISCLAIMER,
                "rule_id": rule_id,
                "scenario_id": scenario_id,
                "rule_reason": reason,
                "component_tip": comp_tip_text,
                "knowledge_backed": iid in pref_rank,
                "matched_types": matched_types,
                "base_pick": it.get("pick"),
                "base_win": it.get("win"),
                "base_games": it.get("games"),
                "low_sample": bool(it.get("low_sample")),
            })
            if len(picked) >= limit:
                return picked
    return picked
