"""基于本机只读 2999 实时面板属性的局内属性建议与暴击溢出预警。

职责：
1. 检测暴击溢出风险（未持有「1336 升级：无尽之刃」等暴击溢出转化海克斯时，实时暴击率 + 候选暴击 > 100% 即标警）；
2. 为 750 金商店属性铁砧 / 属性类海克斯给出实时面板驱动的优先属性排序（AD vs AP、攻速、生命/双抗、穿透、急速）；
3. 所有规则结论显式带 `source="live_stats_rule"`，与统计胜率清晰区分。
"""

from __future__ import annotations

# 明确赠送暴击几率的海克斯 ID（来自 static_bundled.json）
CRIT_GRANTING_AUGMENTS: frozenset[str] = frozenset({
    "1047",  # 关键暴击
    "1048",  # 珠光护手
    "1077",  # 灵魂虹吸
    "1080",  # 会心防御
    "1092",  # 易损
    "1118",  # 会心治疗
    "1328",  # 暴击律动
    "2010",  # 双发快射
    "3123",  # 珠光手镯
})

# 具备暴击溢出收益/转化机制的海克斯（持有后不触发暴击溢出警告）
CRIT_OVERFLOW_SAFE_AUGMENTS: frozenset[str] = frozenset({
    "1336",  # 升级：无尽之刃（暴击几率越高额外暴击伤害越高）
})


def is_crit_augment(augment_id: str, augment_meta: dict | None = None) -> bool:
    aid = str(augment_id or "").strip()
    if aid in CRIT_GRANTING_AUGMENTS:
        return True
    desc = str((augment_meta or {}).get("desc") or "")
    return "获得暴击几率" in desc or "获得 暴击几率" in desc


def is_crit_item(item_or_types: dict | list[str] | tuple[str, ...] | set[str] | None) -> bool:
    if isinstance(item_or_types, dict):
        item_or_types = item_or_types.get("types")
    return "CriticalStrike" in set(item_or_types or ())


def has_crit_overflow_conversion(picked_augments: list[str] | set[str] | tuple[str, ...] | None) -> bool:
    picked = {str(x).strip() for x in (picked_augments or ()) if str(x).strip()}
    return bool(picked & CRIT_OVERFLOW_SAFE_AUGMENTS)


def crit_overflow_warning(
    live_stats: dict | None,
    *,
    picked_augments: list[str] | set[str] | tuple[str, ...] | None = None,
    added_crit: float = 0.25,
) -> dict | None:
    """检测当前面板暴击率叠加候选暴击（默认 +25%）后是否超过 100% 且无溢出转化。"""
    if not isinstance(live_stats, dict):
        return None
    if has_crit_overflow_conversion(picked_augments):
        return None
    cur = float(live_stats.get("crit_chance") or 0.0)
    add = max(0.0, float(added_crit or 0.0))
    if cur < 0.75 or cur + add <= 1.001:
        return None
    cur_pct = int(round(cur * 100))
    over_pct = int(round((cur + add - 1.0) * 100))
    if cur >= 0.99:
        text = f"⚠ 暴击已 {cur_pct}%，再选暴击将溢出（无无尽升级转化）"
        short = "⚠ 暴击已满"
    else:
        text = f"⚠ 当前暴击 {cur_pct}%，再选将溢出约 {over_pct}%（无无尽升级转化）"
        short = f"⚠ 暴击溢出"
    return {
        "overflow": True,
        "current_crit": round(cur, 4),
        "current_crit_pct": cur_pct,
        "overflow_pct": over_pct,
        "short_badge": short,
        "text": text,
        "detail": text,
        "source": "live_stats_rule",
    }


def recommend_stat_anvil(
    live_stats: dict | None,
    *,
    hero_roles: list[str] | tuple[str, ...] | None = None,
    picked_augments: list[str] | set[str] | tuple[str, ...] | None = None,
) -> dict | None:
    """根据当前实时面板属性，为 750g 属性铁砧与属性类海克斯生成优先属性建议。"""
    if not isinstance(live_stats, dict):
        return None
    ad = float(live_stats.get("attack_damage") or 0.0)
    ap = float(live_stats.get("ability_power") or 0.0)
    atk_spd = float(live_stats.get("attack_speed") or 0.0)
    crit = float(live_stats.get("crit_chance") or 0.0)
    hp = float(live_stats.get("max_health") or 0.0)
    armor = float(live_stats.get("armor") or 0.0)
    mr = float(live_stats.get("magic_resist") or 0.0)
    roles = set(hero_roles or ())

    crit_full = crit >= 0.95 and not has_crit_overflow_conversion(picked_augments)
    as_high = atk_spd >= 2.35
    avoid: list[str] = []
    if crit_full:
        avoid.append("暴击几率")
    if as_high:
        avoid.append("攻速")

    # 结合实时面板主属性与英雄定位判定当前流派
    if ap >= 80.0 and ap >= ad * 0.8:
        style = "主法强流"
        priorities = ["法术强度", "法术穿透", "技能急速"]
    elif hp >= 3200.0 and (armor + mr) >= 175.0 and ap < 120.0 and ad < 160.0:
        style = "前排坦度流"
        priorities = ["生命值", "护甲/魔抗", "技能急速"]
    elif crit >= 0.25:
        style = "暴击物理流"
        if crit_full:
            priorities = ["攻击力", "穿甲/护穿", "移速/吸血" if as_high else "攻速"]
        else:
            priorities = ["暴击几率", "攻击力", "攻速" if not as_high else "穿甲/护穿"]
    elif atk_spd >= 1.35 or "marksman" in roles:
        style = "攻速物理流"
        priorities = ["攻击力", "攻速" if not as_high else "穿甲/护穿", "暴击几率" if not crit_full else "吸血"]
    elif "mage" in roles and ad < 120.0:
        style = "法系输出"
        priorities = ["法术强度", "法术穿透", "技能急速"]
    elif "tank" in roles and ad < 130.0 and ap < 80.0:
        style = "前排坦度"
        priorities = ["生命值", "护甲/魔抗", "技能急速"]
    elif "support" in roles and ap < 100.0 and ad < 120.0:
        style = "功能辅助"
        priorities = ["技能急速", "护盾/治疗或法强", "生命值"]
    else:
        style = "物理战士"
        priorities = ["攻击力", "技能急速", "生命值/双抗"]

    crit_pct = int(round(crit * 100))
    warn_bits: list[str] = []
    if crit_full:
        warn_bits.append(f"暴击已 {crit_pct}% ⚠勿再选暴击")
    elif crit >= 0.75 and not has_crit_overflow_conversion(picked_augments):
        warn_bits.append(f"当前暴击 {crit_pct}% 注意防溢出")
    if as_high:
        warn_bits.append(f"攻速 {atk_spd:.2f} 已接近上限")

    summary = f"属性建议({style})：优先 {' / '.join(priorities[:3])}"
    if warn_bits:
        summary += f" · {'；'.join(warn_bits)}"

    cw = crit_overflow_warning(live_stats, picked_augments=picked_augments, added_crit=0.25)
    return {
        "style": style,
        "priorities": priorities[:3],
        "avoid": avoid,
        "crit_full": crit_full,
        "crit_pct": crit_pct,
        "crit_warning": cw,
        "warnings": warn_bits,
        "summary": summary,
        "source": "live_stats_rule",
    }
