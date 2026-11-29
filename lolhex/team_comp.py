"""选人阶段我方整体阵容均衡分析与备选池补位推荐（纯离线规则，零额外开销）。

检测极端阵容短板：
- 全 AD / 缺法伤（对面堆护甲极难打） → 从备选池推荐高胜率法师；
- 全 AP / 缺物理（对面堆魔抗极难打） → 从备选池推荐高胜率射手/物理战士；
- 全脆皮 / 缺前排开团 → 从备选池推荐高胜率坦克/开团战士；
- 偏全肉 / 缺持续输出 → 从备选池推荐高胜率远程输出（射手/法师）。
"""

from __future__ import annotations

NEED_LABELS = {
    "ap": "补法伤",
    "ad": "补物伤",
    "frontline": "补前排",
    "carry": "补输出",
}


def _hero_traits(roles: list[str]) -> set[str]:
    rset = set(roles or ())
    traits: set[str] = set()
    if "mage" in rset:
        traits.add("ap")
    if "marksman" in rset or ((rset & {"assassin", "fighter"}) and "mage" not in rset):
        traits.add("ad")
    if "tank" in rset or ("fighter" in rset and not (rset & {"marksman", "mage"})):
        traits.add("frontline")
    if rset & {"marksman", "mage"}:
        traits.add("carry")
    return traits


def analyze_team_comp(
    store,
    team_ids: list[str] | None,
    bench_ids: list[str] | None = None,
    brief_fn=None,
) -> dict | None:
    """分析我方已选阵容短板，并从备选池（bench）挑出最能补位的英雄（最多 3 位）。"""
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
            "traits": _hero_traits(h.get("roles") or []),
        })
    if len(clean_team) < 3:
        return None

    n = len(clean_team)
    ap_n = sum(1 for h in clean_team if "ap" in h["traits"])
    ad_n = sum(1 for h in clean_team if "ad" in h["traits"])
    front_n = sum(1 for h in clean_team if "frontline" in h["traits"])
    carry_n = sum(1 for h in clean_team if "carry" in h["traits"])

    issues: list[dict] = []
    needs: list[str] = []
    if ap_n == 0 and ad_n >= 3:
        issues.append({"code": "all_ad", "label": "阵容偏全 AD（0 法伤）", "need": "ap"})
        needs.append("ap")
    elif ad_n == 0 and ap_n >= 3:
        issues.append({"code": "all_ap", "label": "阵容偏全 AP（0 物理）", "need": "ad"})
        needs.append("ad")
    if front_n >= 4 and carry_n == 0:
        issues.append({"code": "all_tank", "label": "阵容偏全肉（缺持续输出）", "need": "carry"})
        needs.append("carry")
    elif front_n == 0 and n >= 4:
        issues.append({"code": "no_frontline", "label": "阵容全脆皮（缺前排/开团）", "need": "frontline"})
        needs.append("frontline")

    bench_picks: list[dict] = []
    if needs and bench_ids:
        seen_b: set[str] = set()
        candidates: list[tuple[int, float, dict]] = []
        for raw in bench_ids:
            hid = str(raw)
            if not hid or hid in seen_b or hid in seen or hid not in heroes_map:
                continue
            seen_b.add(hid)
            h = heroes_map[hid]
            traits = _hero_traits(h.get("roles") or [])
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
        bench_picks = [c[2] for c in candidates[:3]]

    summary = ""
    if issues:
        issue_txt = " · ".join(i["label"] for i in issues)
        if bench_picks:
            picks_txt = "、".join(
                f"{p['name']}({p['reason']}" + (f" {p['win'] * 100:.1f}%" if p.get("win") is not None else "") + ")"
                for p in bench_picks[:2]
            )
            summary = f"⚠ {issue_txt} → 备选建议：{picks_txt}"
        else:
            need_txt = " / ".join(NEED_LABELS[nd] for nd in needs)
            summary = f"⚠ {issue_txt}（建议优先{need_txt}）"

    return {
        "counts": {"ap": ap_n, "ad": ad_n, "frontline": front_n, "carry": carry_n, "total": n},
        "issues": issues,
        "needs": needs,
        "bench_picks": bench_picks,
        "summary": summary,
    }
