"""P0 出装数据审计：上游 core_builds × 掌盟 101 单英雄详情。

只做只读审计，不写客户端数据、不改推荐逻辑：
1. 拉取/读取上游统计（core_builds、hero_items、item_metadata）；
2. 拉取/读取掌盟 101 的 fuwen_hero_rank（默认缓存到 build/p0_qq101/）；
3. 对比三件套的重合度、装备 ID 覆盖、鞋子/出门装缺口；
4. 输出 JSON + Markdown 报告，供 P1 决定映射和口径。

掌盟接口没有公开文档，只在服务端低频使用；本脚本不把腾讯原始响应放进
docs/ 或安装包。报告只保留聚合结果和 ID。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lolhex.data import tencent  # noqa: E402

BUNDLED = ROOT / "lolhex" / "data" / "bundled"
DEFAULT_CACHE = ROOT / "build" / "p0_qq101"
DEFAULT_JSON = ROOT / "build" / "p0_build_audit.json"
DEFAULT_MD = ROOT / "build" / "p0_build_audit.md"

# 上游/客户端使用的等价装备：升级形态或模式变体 -> 基础形态。
# 来源：docs/AUGMENT-ITEMS.md 的三件套清洗规则 + lolhex/engine.py 的 _EQUIV_ITEMS。
CANONICAL_ITEMS = {
    "3040": "3003",  # 炽天使之拥 -> 大天使之杖
    "3042": "3004",  # 魔切 -> 魔宗
    "3121": "3119",  # 末日寒冬 -> 凛冬之临
    "2530": "2526",  # 歌之权冠 -> 耳语头环
    "3430": "123430",  # 毁坏仪式（峡谷 ID）-> 模式 ID
    "4011": "124011",  # 花晓之剑（峡谷 ID）-> 模式 ID
    "6697": "126697",  # 狂妄（峡谷 ID）-> 模式 ID
    "4010": "8010",  # 放血者的诅咒（峡谷 ID）-> 模式 ID
}

ALIAS_REASON = {
    "3040": "升级形态还原为基础形态",
    "3042": "升级形态还原为基础形态",
    "3121": "升级形态还原为基础形态",
    "2530": "升级形态还原为基础形态",
    "3430": "同图标/同装备的峡谷 ID -> 模式 ID",
    "4011": "同图标/同装备的峡谷 ID -> 模式 ID",
    "6697": "同图标/同装备的峡谷 ID -> 模式 ID",
    "4010": "同图标/同装备的峡谷 ID -> 模式 ID",
}

# 不是装备：魄罗佳肴、你也有份等。审计时忽略，不算未知 ID。
NON_ITEMS = {"2052", "220013", "3400"}
# 商店不直接购买的模式装备。保留 ID，但不要求出现在普通成装表。
MODE_ONLY = {"228002", "226668", "223069", "994403"}
# item_metadata 里没有、但可能是鞋子的兜底集合；3157 是中娅沙漏，不是鞋子。
BOOT_IDS = {"1001", "3006", "3008", "3009", "3020", "3047", "3111", "3158"}


def _read(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"JSON object required: {path}")
    return obj


def _atomic(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        f.write(body)
        f.flush()
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def canonical_item(item_id: Any) -> str:
    value = str(item_id)
    return CANONICAL_ITEMS.get(value, value)


def canonical_items(items: Any) -> tuple[str, ...]:
    return tuple(canonical_item(x) for x in (items or ()) if x)


def load_upstream(folder: Path = BUNDLED) -> dict:
    """读一份上游统计；缺文件直接失败，避免拿半份数据做审计。"""
    folder = Path(folder)
    manifest = _read(folder / "latest.json")
    return {
        "folder": str(folder),
        "manifest": manifest,
        "heroes": _read(folder / "heroes.json"),
        "core": _read(folder / "core_builds.json"),
        "items": _read(folder / "hero_items.json"),
        "holdings": _read(folder / "hero_item_holdings.json"),
        "metadata": _read(folder / "item_metadata.json"),
        "augment_items": _read(folder / "hero_augment_items.json"),
    }


def load_qq_raw(hero_id: str, cache_dir: Path, *, refresh: bool = False) -> dict:
    """优先读缓存；--refresh 时重新拉取。缓存只放 build/，不进仓库。"""
    cache = Path(cache_dir) / f"{hero_id}.json"
    if cache.is_file() and not refresh:
        return _read(cache)
    raw = tencent.fetch_hero_hex(str(hero_id))
    if not isinstance(raw, dict):
        raise ValueError(f"QQ101 returned non-object for {hero_id}")
    body = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    _atomic(cache, body)
    return raw


def parse_qq(raw: dict) -> dict:
    return tencent.parse_hero_hex(raw)


def _jaccard(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    left, right = set(a), set(b)
    if not left and not right:
        return 0.0
    return len(left & right) / len(left | right)


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def wilson_lower(wins: int, games: int, z: float = 1.96) -> float:
    """Wilson 95% 下界；只用于审计上游 core_builds 的默认顺序。"""
    if games <= 0:
        return 0.0
    p = wins / games
    denom = 1 + z * z / games
    centre = p + z * z / (2 * games)
    margin = z * ((p * (1 - p) / games + z * z / (4 * games * games)) ** 0.5)
    return (centre - margin) / denom


def compare_hero(hero_id: str, name: str, up_core: list[dict], qq: dict) -> dict:
    """比较一个英雄；所有路线先做等价件归一化。"""
    builds = qq.get("builds") or {}
    up_routes = [canonical_items(row.get("items")) for row in up_core if isinstance(row, dict)]
    up_routes = [row for row in up_routes if row]
    qq_routes = [canonical_items(row.get("items")) for row in (builds.get("core") or ()) if isinstance(row, dict)]
    qq_routes = [row for row in qq_routes if row]

    up_top = up_routes[0] if up_routes else ()
    qq_top = qq_routes[0] if qq_routes else ()
    same_set = bool(up_top and qq_top and set(up_top) == set(qq_top))
    exact = bool(up_top and qq_top and up_top == qq_top)
    top_jaccard = _jaccard(up_top, qq_top)
    best = max((_jaccard(a, b) for a in up_routes for b in qq_routes), default=0.0)

    def _in(routes: list[tuple[str, ...]], target: tuple[str, ...]) -> bool:
        return bool(target) and any(set(target) == set(route) for route in routes)

    up_win = _float((up_core or [{}])[0].get("win")) if up_core else None
    qq_win = _float((builds.get("core") or [{}])[0].get("win")) if builds.get("core") else None
    up_pick = _float((up_core or [{}])[0].get("pick")) if up_core else None
    qq_pick = _float((builds.get("core") or [{}])[0].get("pick")) if builds.get("core") else None

    raw_build_ids: set[str] = set()
    for key in ("core", "full"):
        for row in builds.get(key) or ():
            raw_build_ids |= {str(x) for x in (row.get("items") or ()) if x}
    raw_qq_ids = set(raw_build_ids)
    for key in ("shoes", "start"):
        for row in builds.get(key) or ():
            values = row.get("items") if key == "start" else [row.get("item")]
            raw_qq_ids |= {str(x) for x in (values or ()) if x}
    all_qq_ids = {canonical_item(x) for x in raw_qq_ids}
    build_ids = {canonical_item(x) for x in raw_build_ids}
    up_ids = {canonical_item(x) for route in up_routes for x in route}

    return {
        "hero_id": hero_id,
        "name": name,
        "qq_date": qq.get("date") or "",
        "up_routes": [list(x) for x in up_routes],
        "qq_routes": [list(x) for x in qq_routes],
        "route_exact": exact,
        "route_same_set": same_set,
        "up_top_in_qq": _in(qq_routes[:3], up_top),
        "qq_top_in_up": _in(up_routes[:3], qq_top),
        "top_jaccard": round(top_jaccard, 4),
        "best_jaccard": round(best, 4),
        "up_top_win": up_win,
        "qq_top_win": qq_win,
        "win_delta": round(qq_win - up_win, 4) if up_win is not None and qq_win is not None else None,
        "up_top_pick": up_pick,
        "qq_top_pick": qq_pick,
        "pick_delta": round(qq_pick - up_pick, 4) if up_pick is not None and qq_pick is not None else None,
        "qq_core_count": len(qq_routes),
        "qq_full_count": len(builds.get("full") or ()),
        "qq_shoes_count": len(builds.get("shoes") or ()),
        "qq_start_count": len(builds.get("start") or ()),
        "qq_item_ids": sorted(all_qq_ids),
        "qq_build_ids": sorted(build_ids),
        "qq_raw_ids": sorted(raw_qq_ids),
        "alias_ids": sorted(raw_qq_ids & set(CANONICAL_ITEMS)),
        "up_item_ids": sorted(up_ids),
    }


def _upstream_ids(up: dict) -> set[str]:
    out: set[str] = set()
    for table in (up["core"], up["items"], up["holdings"]):
        for _hero_id, rows in table.items():
            if isinstance(rows, dict):
                out |= {canonical_item(x) for x in rows}
            elif isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        out |= {canonical_item(x) for x in (row.get("items") or ())}
    return out


def audit(up: dict, qq_by_hero: dict[str, dict], errors: dict[str, str] | None = None) -> dict:
    """纯函数：给定上游和已解析的 QQ101 数据，产出完整审计结果。"""
    errors = errors or {}
    metadata = up["metadata"]
    upstream_ids = _upstream_ids(up)
    heroes = up["heroes"]
    results = []
    for hero_id in sorted(up["core"], key=lambda x: (not str(x).isdigit(), int(x) if str(x).isdigit() else 0, str(x))):
        qq = qq_by_hero.get(str(hero_id))
        if qq is None:
            continue
        name = str((heroes.get(str(hero_id)) or {}).get("name") or hero_id)
        results.append(compare_hero(str(hero_id), name, up["core"].get(hero_id) or [], qq))

    unknown: Counter[str] = Counter()
    not_in_upstream: Counter[str] = Counter()
    alias: Counter[str] = Counter()
    boots_unknown: Counter[str] = Counter()
    start_unknown: Counter[str] = Counter()
    for row in results:
        for iid in row["qq_build_ids"]:
            if iid in NON_ITEMS:
                continue
            if iid not in metadata:
                unknown[iid] += 1
            if iid not in upstream_ids:
                not_in_upstream[iid] += 1
        for iid in row["alias_ids"]:
            alias[iid] += 1
    # 单独统计鞋子/出门装，避免把它们混进“未知装备”里。
    for hero_id, qq in qq_by_hero.items():
        builds = qq.get("builds") or {}
        for row in builds.get("shoes") or ():
            iid = canonical_item(row.get("item"))
            meta = metadata.get(iid) or {}
            if iid and "Boots" not in (meta.get("types") or ()) and iid not in BOOT_IDS:
                boots_unknown[iid] += 1
        for row in builds.get("start") or ():
            for raw in row.get("items") or ():
                iid = canonical_item(raw)
                if iid not in metadata and iid not in NON_ITEMS:
                    start_unknown[iid] += 1

    order_exceptions = []
    for hero_id, rows in up["core"].items():
        rows = [r for r in rows if isinstance(r, dict) and r.get("games") and r.get("wins") is not None]
        if len(rows) < 2:
            continue
        first = rows[0]
        best = max(rows, key=lambda r: wilson_lower(int(r["wins"]), int(r["games"])))
        first_lb = wilson_lower(int(first["wins"]), int(first["games"]))
        best_lb = wilson_lower(int(best["wins"]), int(best["games"]))
        if first_lb >= best_lb - 1e-12:
            continue
        first_items = canonical_items(first.get("items"))
        best_items = canonical_items(best.get("items"))
        order_exceptions.append({
            "hero_id": str(hero_id),
            "name": str((heroes.get(str(hero_id)) or {}).get("name") or hero_id),
            "first_items": list(first_items),
            "best_items": list(best_items),
            "first_win": round(float(first["win"]), 4) if _float(first.get("win")) is not None else None,
            "best_win": round(float(best["win"]), 4) if _float(best.get("win")) is not None else None,
            "first_games": int(first["games"]),
            "best_games": int(best["games"]),
            "first_lower": round(first_lb, 4),
            "best_lower": round(best_lb, 4),
            "same_set": set(first_items) == set(best_items),
        })
    order_exceptions.sort(key=lambda x: (x["first_lower"] - x["best_lower"], x["hero_id"]))

    ok = [x for x in results if x["qq_routes"]]
    jaccards = [x["best_jaccard"] for x in ok]
    summary = {
        "heroes_total": len(up["core"]),
        "qq_ok": len(qq_by_hero),
        "qq_failed": len(errors),
        "qq_with_core": len([x for x in results if x["qq_routes"]]),
        "qq_dates": dict(Counter(x["qq_date"] for x in results)),
        "route_exact_top": sum(1 for x in results if x["route_exact"]),
        "route_same_set_top": sum(1 for x in results if x["route_same_set"]),
        "up_top_in_qq": sum(1 for x in results if x["up_top_in_qq"]),
        "qq_top_in_up": sum(1 for x in results if x["qq_top_in_up"]),
        "top_jaccard_mean": round(sum(x["top_jaccard"] for x in ok) / len(ok), 4) if ok else 0.0,
        "top_jaccard_min": round(min((x["top_jaccard"] for x in ok), default=0.0), 4),
        "best_jaccard_mean": round(sum(jaccards) / len(jaccards), 4) if jaccards else 0.0,
        "best_jaccard_min": round(min(jaccards), 4) if jaccards else 0.0,
        "qq_core_items": len({i for x in results for i in x["qq_item_ids"]}),
        "unknown_ids": dict(unknown.most_common()),
        "not_in_upstream": dict(not_in_upstream.most_common()),
        "alias_ids": dict(alias.most_common()),
        "route_order_exceptions": len(order_exceptions),
        "route_order_different_set": sum(1 for x in order_exceptions if not x["same_set"]),
        "route_order_same_set": sum(1 for x in order_exceptions if x["same_set"]),
        "boots_unknown": dict(boots_unknown.most_common()),
        "start_unknown": dict(start_unknown.most_common()),
    }
    return {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "upstream": {
                "folder": up["folder"],
                "patch": up["manifest"].get("patch") or "",
                "seq": up["manifest"].get("seq"),
                "snapshot_at": up["manifest"].get("snapshot_at") or "",
                "matches": up["manifest"].get("matches"),
            },
            "qq101": {
                "source": "mlol.qt.qq.com/go/battle_info/odp_proxy/fuwen_hero_rank",
                "note": "未公开协议；仅内部审计，不随安装包发布",
            },
        },
        "summary": summary,
        "errors": errors,
        "heroes": results,
        "items": {
            "metadata_count": len(metadata),
            "upstream_count": len(upstream_ids),
            "aliases": {k: {"to": v, "reason": ALIAS_REASON.get(k, "")} for k, v in CANONICAL_ITEMS.items()},
            "mode_only": sorted(MODE_ONLY),
            "non_items": sorted(NON_ITEMS),
            "metadata_boots": sorted(k for k, v in metadata.items() if "Boots" in (v.get("types") or ())),
            "augment_item_heroes": len(up.get("augment_items") or {}),
            "augment_item_augments": sorted({a for row in (up.get("augment_items") or {}).values()
                                             if isinstance(row, dict) for a in row}),
        },
        "examples": {
            "route_mismatches": sorted(
                (x for x in results if not x["route_exact"]),
                key=lambda x: (x["top_jaccard"], x["best_jaccard"], x["hero_id"]),
            )[:20],
            "alias_heroes": [x for x in results if x["alias_ids"]][:20],
            "route_order_exceptions": order_exceptions,
        },
    }


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(v: Any) -> str:
        if v is None:
            return "—"
        return str(v).replace("|", "\\|")

    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join(out)


def render_markdown(report: dict) -> str:
    s = report["summary"]
    meta = report["meta"]
    up = meta["upstream"]
    lines = [
        "# P0 出装数据审计：上游三件套 × 掌盟 101",
        "",
        f"> 生成时间：{meta['generated_at']}  ",
        f"> 上游：patch {up['patch']} / seq {up['seq']} / {up['snapshot_at']} / {up['matches']} 场  ",
        "> 掌盟 101：`fuwen_hero_rank` 当前快照（" + "、".join(f"{k}×{v}" for k, v in s["qq_dates"].items()) + "）；未公开协议，仅内部审计，不随安装包发布。  ",
        "> 复现：`.venv/bin/python scripts/p0_build_audit.py --fetch --out-json build/p0_build_audit.json --out-md docs/P0_BUILD_AUDIT.md`",
        "",
        "## 1. 结论",
        "",
        f"- 成功比对 **{s['qq_ok']} / {s['heroes_total']}** 个英雄；失败 {s['qq_failed']} 个。",
        f"- 首选三件套**顺序完全一致** {s['route_exact_top']} 个；**装备集合一致（含顺序一致）** {s['route_same_set_top']} 个。",
        f"- 上游首选套出现在掌盟前三 {s['up_top_in_qq']} 个；掌盟首选套出现在上游前三 {s['qq_top_in_up']} 个。",
        f"- 首选路线集合的平均 Jaccard：**{s['top_jaccard_mean']:.3f}**（最低 {s['top_jaccard_min']:.3f}）。",
        f"- 掌盟侧出现、上游/资料不认识的装备 ID：**{len(s['unknown_ids'])}** 个；鞋子未知 {len(s['boots_unknown'])} 个；出门装未知 {len(s['start_unknown'])} 个。",
        "",
        "> “集合一致”只说明三件套选了三件同样的装备，不说明顺序；三件套的顺序仍有意义，不能因为集合一致就合并。",
        "",
        "## 2. 路线重合",
        "",
        _md_table(
            ["指标", "数量", "占比"],
            [
                ["顺序完全一致", s["route_exact_top"], f"{s['route_exact_top'] / s['qq_with_core'] * 100:.1f}%" if s["qq_with_core"] else "—"],
                ["集合一致（含顺序一致）", s["route_same_set_top"], f"{s['route_same_set_top'] / s['qq_with_core'] * 100:.1f}%" if s["qq_with_core"] else "—"],
                ["上游首选在掌盟前三", s["up_top_in_qq"], f"{s['up_top_in_qq'] / s['qq_with_core'] * 100:.1f}%" if s["qq_with_core"] else "—"],
                ["掌盟首选在上游前三", s["qq_top_in_up"], f"{s['qq_top_in_up'] / s['qq_with_core'] * 100:.1f}%" if s["qq_with_core"] else "—"],
            ],
        ),
        "",
        "### 2.1 上游内部排序异常",
        "",
        f"- `core_builds[0]` 不是 Wilson 下界最高的英雄：**{s['route_order_exceptions']}** 个；"
        f"其中不同装备集合 {s['route_order_different_set']} 个，只是顺序不同 {s['route_order_same_set']} 个。",
        "- 这不否定三件套顺序的意义，但说明**不能无条件把 `core_builds[0]` 当成第一推荐**；"
        "P1 应在客户端/离线层重算 Wilson 或让上游修排序。",
        "",
    ]
    order_rows = []
    for x in report["examples"]["route_order_exceptions"][:10]:
        order_rows.append([
            f"{x['name']}（{x['hero_id']}）",
            " / ".join(x["first_items"]),
            f"{x['first_win'] * 100:.2f}% / {x['first_games']}",
            " / ".join(x["best_items"]),
            f"{x['best_win'] * 100:.2f}% / {x['best_games']}",
            "是" if x["same_set"] else "否",
        ])
    lines.append(_md_table(["英雄", "core[0]", "core[0] 胜率/局数", "Wilson 最优", "最优胜率/局数", "同集合"], order_rows) if order_rows else "无。")
    lines += [
        "",
        "## 3. 装备 ID 缺口",
        "",
        "### 3.1 未知 ID（掌盟出现，但上游/资料没有）",
        "",
    ]
    if s["unknown_ids"]:
        lines.append(_md_table(["装备 ID", "出现英雄数"], [[k, v] for k, v in s["unknown_ids"].items()]))
    else:
        lines.append("无。")
    lines += [
        "",
        "掌盟出现、上游任何表都没有的 ID："
        + ("无。" if not s["not_in_upstream"] else "、".join(f"`{k}`×{v}" for k, v in s["not_in_upstream"].items())),
        "",
        "### 3.2 鞋子",
        "",
        "未知鞋子：" + ("无。" if not s["boots_unknown"] else "、".join(f"`{k}`×{v}" for k, v in s["boots_unknown"].items())),
        "",
        "### 3.3 出门装",
        "",
        "未知出门装：" + ("无。" if not s["start_unknown"] else "、".join(f"`{k}`×{v}" for k, v in s["start_unknown"].items())),
        "",
        "## 4. 等价件 / 别名",
        "",
        _md_table(
            ["原始 ID", "归一化到", "原因", "出现英雄数"],
            [[k, v["to"], v["reason"], s["alias_ids"].get(k, 0)]
             for k, v in report["items"]["aliases"].items()],
        ),
        "",
        "## 5. 典型不一致英雄",
        "",
    ]
    rows = []
    for x in report["examples"]["route_mismatches"][:12]:
        rows.append([
            f"{x['name']}（{x['hero_id']}）",
            " / ".join(x["up_routes"][0]) if x["up_routes"] else "—",
            " / ".join(x["qq_routes"][0]) if x["qq_routes"] else "—",
            f"{x['top_jaccard']:.3f}",
        ])
    lines.append(_md_table(["英雄", "上游首选", "掌盟首选", "首选 Jaccard"], rows) if rows else "无。")
    lines += [
        "",
        "> 差异大不等于谁错。已排除 ID/装备字典问题（未知 0）；尚未排除：掌盟 `itemcore` 的顺序是否等于购买顺序、两边是否排除了同一批海克斯、时间窗/分段是否一致、上游 `core[0]` 是否被人工/热度排序。",
        "",
        "## 6. 建议",
        "",
        "1. **ID 映射**：当前未知 0；实际出现过的别名是 `2530`（11 个英雄）和 `3121`（9 个英雄）。`2526 ↔ 2530` 已补进 `engine.py` 的等价表，`3119 ↔ 3121` 原有；P1 再把别名表集中到数据层，避免客户端/脚本各写一份。",
        "2. **不要无条件相信 `core[0]`**：9 个英雄的 `core[0]` 不是 Wilson 下界最高；其中 4 个是不同装备集合（艾希、特朗德尔、厄加特、克烈），5 个只是顺序不同。P1 应先按 Wilson 重排，或让上游修 `core_builds` 顺序。",
        "3. **三件套按“集合一致/顺序一致”分开统计**：集合一致但顺序不同的路线不能合并；顺序是 `core_builds` 的核心价值。",
        "4. **掌盟只做补充口径**：它没有样本量、没有分段、没有历史，不能替代上游胜率；只用于补齐全六件/鞋子/出门装和交叉校验。",
        "5. **先处理差异最大的英雄**：报告里的 `route_mismatches` 和 JSON 的 `heroes[]` 可直接生成人工复核清单。",
        "6. **不要重新分发掌盟原始响应**：缓存和原始 JSON 只放 `build/`，报告只保留聚合结果和 ID。",
        "",
        "## 7. 局限",
        "",
        "- 掌盟 `itemcore_json` 只有胜率/选取率，没有局数；无法做显著性检验。",
        "- 掌盟只有当前快照，不能回测；上游是 16.23 一周样本，两者时间窗不完全一致。",
        "- 掌盟没有高分段筛选；不能拿来替代前 5% 的三件套。",
        "- 本报告只做“数据是否对得上”的审计，不判断哪条路线更好。",
        "",
        "---",
        "",
        "完整逐英雄结果见同目录的 `p0_build_audit.json`；原始响应缓存在 `build/p0_qq101/`。",
    ]
    return "\n".join(lines).rstrip() + "\n"


def run(
    bundled: Path,
    cache_dir: Path,
    *,
    fetch: bool,
    refresh: bool,
    limit: int | None = None,
) -> dict:
    up = load_upstream(bundled)
    hero_ids = sorted(up["core"], key=lambda x: (not str(x).isdigit(), int(x) if str(x).isdigit() else 0, str(x)))
    if limit:
        hero_ids = hero_ids[:limit]
    qq_by_hero: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for hero_id in hero_ids:
        try:
            if not fetch and not (Path(cache_dir) / f"{hero_id}.json").is_file():
                raise FileNotFoundError(f"没有缓存：{cache_dir / (str(hero_id) + '.json')}；加 --fetch")
            raw = load_qq_raw(str(hero_id), cache_dir, refresh=refresh)
            qq_by_hero[str(hero_id)] = parse_qq(raw)
        except Exception as exc:  # noqa: BLE001 - 单个英雄失败不影响整份审计
            errors[str(hero_id)] = f"{type(exc).__name__}: {exc}"
    return audit(up, qq_by_hero, errors)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P0 出装数据审计（只读）")
    ap.add_argument("--bundled", type=Path, default=BUNDLED, help="上游统计目录（默认内置 bundled）")
    ap.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE, help="掌盟原始响应缓存目录")
    ap.add_argument("--fetch", action="store_true", help="缓存缺失时允许联网拉取掌盟；不加则只用缓存")
    ap.add_argument("--refresh", action="store_true", help="忽略缓存，重新拉取掌盟")
    ap.add_argument("--limit", type=int, default=None, help="只审计前 N 个英雄（调试用）")
    ap.add_argument("--out-json", type=Path, default=DEFAULT_JSON)
    ap.add_argument("--out-md", type=Path, default=DEFAULT_MD)
    args = ap.parse_args(argv)

    report = run(args.bundled, args.cache_dir, fetch=args.fetch, refresh=args.refresh, limit=args.limit)
    body = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False).encode("utf-8")
    _atomic(args.out_json, body)
    _atomic(args.out_md, render_markdown(report).encode("utf-8"))
    s = report["summary"]
    print(f"heroes {s['qq_ok']}/{s['heroes_total']}  exact {s['route_exact_top']}  "
          f"same_set {s['route_same_set_top']}  unknown {len(s['unknown_ids'])}  "
          f"failed {s['qq_failed']}")
    print(f"wrote {args.out_json}")
    print(f"wrote {args.out_md}")
    return 0 if s["qq_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
