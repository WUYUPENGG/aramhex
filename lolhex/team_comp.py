"""选人阶段我方整体阵容均衡分析与备选池补位推荐（纯离线规则，零额外开销）。

检测大乱斗常见失衡阵容并推荐备选池/英雄卡补位：
- 射手过多 / 全射手（≥3 射手） → 优先补前排，若 0 法伤同时补法伤；
- 法师过多 / 全法师（≥3 法师） → 优先补前排，若 0 物伤同时补物伤；
- 全 AD / 缺法伤（对面堆护甲极难打） → 从备选池推荐高胜率法师；
- 全 AP / 缺物理（对面堆魔抗极难打） → 从备选池推荐高胜率射手/物理战士；
- 全脆皮 / 缺前排开团（0 前排且 ≥3 人） → 从备选池推荐高胜率坦克/开团战士；
- 偏全肉 / 缺持续输出 → 从备选池推荐高胜率远程输出（射手/法师）。
"""

from __future__ import annotations

NEED_LABELS = {
    "ap": "补法伤",
    "ad": "补物伤",
    "frontline": "补前排",
    "carry": "补输出",
}

# 轻装战士/切入/刺客型战士：即便官方旧标签带 fighter 或 tank（如赵信 5、剑圣 11），也不算主承伤前排
NON_FRONTLINE_FIGHTERS: frozenset[str] = frozenset({
    "5",    # 赵信
    "11",   # 易（剑圣）
    "23",   # 泰达米尔
    "24",   # 贾克斯
    "39",   # 艾瑞莉娅
    "64",   # 李青
    "92",   # 锐雯
    "114",  # 菲奥娜
    "131",  # 黛安娜
    "141",  # 凯隐
    "157",  # 亚索
    "164",  # 卡蜜尔
    "200",  # 卑尔维斯
    "233",  # 贝蕾亚
    "234",  # 佛耶戈
    "266",  # 亚托克斯
    "777",  # 永恩
    "887",  # 格温
    "895",  # 尼菈
})


def is_true_frontline(roles: list[str] | None, hero_id: str | None = None) -> bool:
    """判断是否为真正能顶前排承伤/开团的坦克或重装（排除剑圣/赵信/亚索/永恩/凯隐等轻装战士与刺客）。"""
    rset = set(roles or ())
    hid = str(hero_id or "").strip()
    if hid and hid in NON_FRONTLINE_FIGHTERS:
        return False
    if "assassin" in rset or "marksman" in rset or "mage" in rset:
        return False
    return "tank" in rset


def _hero_traits(roles: list[str], hero_id: str | None = None) -> set[str]:
    rset = set(roles or ())
    traits: set[str] = set()
    if "marksman" in rset:
        traits.add("marksman")
    if "mage" in rset:
        traits.add("mage")
        traits.add("ap")
    if "tank" in rset and is_true_frontline(roles, hero_id):
        traits.add("tank")
    if "fighter" in rset:
        traits.add("fighter")
    if "support" in rset:
        traits.add("support")
    if "marksman" in rset or ((rset & {"assassin", "fighter"}) and "mage" not in rset):
        traits.add("ad")
    if is_true_frontline(roles, hero_id):
        traits.add("frontline")
    if rset & {"marksman", "mage"}:
        traits.add("carry")
    return traits


def _pick_candidates(
    heroes_map: dict,
    pool_ids: list[str] | None,
    exclude_ids: set[str],
    needs: list[str],
    brief_fn=None,
    limit: int = 3,
) -> list[dict]:
    if not needs or not pool_ids:
        return []
    seen_p: set[str] = set()
    candidates: list[tuple[int, float, dict]] = []
    for raw in pool_ids:
        hid = str(raw)
        if not hid or hid in seen_p or hid in exclude_ids or hid not in heroes_map:
            continue
        seen_p.add(hid)
        h = heroes_map[hid]
        traits = _hero_traits(h.get("roles") or [], hid)
        matched = [nd for nd in needs if nd in traits]
        if not matched:
            continue
        brief = brief_fn(hid) if callable(brief_fn) else {}
        win = brief.get("win")
        grade = brief.get("grade")
        reason = "/".join(NEED_LABELS[m] for m in matched[:2])
        candidates.append((
            len(matched),
            float(win) if isinstance(win, (int, float)) else 0.5,
            {
                "hero_id": hid,
                "name": h.get("name") or hid,
                "reason": reason,
                "needs": matched,
                "win": win,
                "grade": grade,
            },
        ))
    candidates.sort(key=lambda x: (-x[0], -x[1]))
    return [c[2] for c in candidates[:limit]]


def analyze_team_comp(
    store,
    team_ids: list[str] | None,
    bench_ids: list[str] | None = None,
    brief_fn=None,
    card_ids: list[str] | None = None,
) -> dict | None:
    """分析我方已选阵容短板，并从备选池（bench）/ 英雄卡（cards）挑出最能补位的英雄（最多 3 位）。"""
    heroes_map = getattr(store, "heroes", None) or {}
    clean_team: list[dict] = []
    seen: set[str] = set()
    for raw in team_ids or ():
        hid = str(raw)
        if not hid or hid in seen or hid not in heroes_map:
            continue
        seen.add(hid)
        h = heroes_map[hid]
        clean_team.append({
            "hero_id": hid,
            "name": h.get("name") or hid,
            "traits": _hero_traits(h.get("roles") or [], hid),
        })
    if len(clean_team) < 3:
        return None

    n = len(clean_team)
    ap_n = sum(1 for h in clean_team if "ap" in h["traits"])
    ad_n = sum(1 for h in clean_team if "ad" in h["traits"])
    front_n = sum(1 for h in clean_team if "frontline" in h["traits"])
    carry_n = sum(1 for h in clean_team if "carry" in h["traits"])
    marksman_n = sum(1 for h in clean_team if "marksman" in h["traits"])
    mage_n = sum(1 for h in clean_team if "mage" in h["traits"])

    issues: list[dict] = []
    needs: list[str] = []

    def _add_need(nd: str) -> None:
        if nd not in needs:
            needs.append(nd)

    if marksman_n >= 3:
        lbl = f"全射手阵容（{marksman_n} 射手）" if marksman_n == n else f"射手过多（{marksman_n} 射手）"
        issues.append({"code": "too_many_marksmen", "label": lbl, "need": "frontline"})
        _add_need("frontline")
    if mage_n >= 3:
        lbl = f"全法师阵容（{mage_n} 法师）" if mage_n == n else f"法师过多（{mage_n} 法师）"
        issues.append({"code": "too_many_mages", "label": lbl, "need": "frontline"})
        _add_need("frontline")

    if ap_n == 0 and ad_n >= 3:
        issues.append({"code": "all_ad", "label": "阵容偏全 AD（0 法伤）", "need": "ap"})
        _add_need("ap")
    elif ad_n == 0 and ap_n >= 3:
        issues.append({"code": "all_ap", "label": "阵容偏全 AP（0 物理）", "need": "ad"})
        _add_need("ad")

    if front_n >= 4 and carry_n == 0:
        issues.append({"code": "all_tank", "label": "阵容偏全肉（缺持续输出）", "need": "carry"})
        _add_need("carry")
    elif front_n == 0 and n >= 3:
        issues.append({"code": "no_frontline", "label": "阵容全脆皮（缺前排/开团）", "need": "frontline"})
        _add_need("frontline")

    bench_picks = _pick_candidates(heroes_map, bench_ids, seen, needs, brief_fn=brief_fn, limit=3)
    card_picks = _pick_candidates(heroes_map, card_ids, seen, needs, brief_fn=brief_fn, limit=3)

    comp_bits: list[str] = [f"{front_n}前排"]
    if marksman_n:
        comp_bits.append(f"{marksman_n}射手")
    if mage_n:
        comp_bits.append(f"{mage_n}法师")
    if not marksman_n and ad_n:
        comp_bits.append(f"{ad_n}物伤")
    if not mage_n and ap_n:
        comp_bits.append(f"{ap_n}法伤")
    composition_text = f"我方 {n} 人：" + "·".join(comp_bits)

    summary = ""
    if issues:
        issue_txt = " · ".join(i["label"] for i in issues[:2])
        if bench_picks:
            picks_txt = "、".join(
                f"{p['name']}({p['reason']}" + (f" {p['win'] * 100:.1f}%" if p.get("win") is not None else "") + ")"
                for p in bench_picks[:2]
            )
            summary = f"⚠ {issue_txt} → 备选建议：{picks_txt}"
        else:
            need_txt = " / ".join(NEED_LABELS[nd] for nd in needs)
            summary = f"⚠ {issue_txt}（建议优先{need_txt}）"

    banner_text = summary if summary else f"✓ {composition_text}（阵容较均衡）"

    return {
        "counts": {
            "ap": ap_n,
            "ad": ad_n,
            "frontline": front_n,
            "carry": carry_n,
            "marksman": marksman_n,
            "mage": mage_n,
            "total": n,
        },
        "balanced": len(issues) == 0,
        "composition_text": composition_text,
        "issues": issues,
        "needs": needs,
        "bench_picks": bench_picks,
        "card_picks": card_picks,
        "summary": summary,
        "banner_text": banner_text,
    }
