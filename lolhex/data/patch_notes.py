"""国服《英雄联盟》官方版本公告解析与海克斯大乱斗专属改动提醒。

职责：
1. 从腾讯国服官方公告接口（lol.qq.com / apps.game.qq.com，免鉴权只读 GET）抓取最新
   「XX.YY版本更新公告」与后续 LoL「不停机更新公告」，严格过滤《云顶之弈》公告。
2. 仅提取「海克斯大乱斗」专属改动（英雄平衡修正 + 强化符文新增/增强/削弱/调整），
   绝不混入召唤师峡谷全模式长篇技能说明，保证局内浮窗与三选一卡片精炼高信噪比。
3. 对比公告版本/发布时间与统计数据集采样窗（PublicStore.status()），判定是否存在
   数据同步延迟（stats_lag），供三选一卡片、符文介绍榜与局内悬浮窗提示玩家结合改动判断。
4. 启动秒载本地缓存或内置离线快照（patch_notes_bundled.json），后台 6 小时静默刷新。
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import http
from ..config import atomic_write_text

log = logging.getLogger(__name__)

LIST_URL = "https://apps.game.qq.com/cmc/zmMcnTargetContentList?r0=json&page=1&num={num}&target={target}&source=web_pc"
DETAIL_URL = "https://apps.game.qq.com/wmp/v3.1/public/searchNews.php?p0=3&source=web_pc&id={docid}"
REFERER = "https://lol.qq.com/"
BUNDLED_PATH = Path(__file__).with_name("patch_notes_bundled.json")
REFRESH_INTERVAL_S = 6 * 3600

# 仅关注「海克斯大乱斗」专属章节及其子标题
_ARAM_SECTION_HEADERS = {"海克斯大乱斗", "极地大乱斗：海克斯大乱斗"}
_STOP_SUBSECTIONS = {
    "赛季之星", "系统", "BUG修复", "BUG 修复", "问题修复", "外观", "皮肤",
    "战利品", "极地大乱斗", "斗魂竞技场", "云顶之弈", "快速模式", "排位赛",
    "装备", "符文", "召唤师峡谷", "精选皮肤", "个性化内容",
}
_HERO_SUBHEADERS = {"英雄", "英雄调整", "英雄平衡性调整", "英雄平衡"}
_AUG_SUBHEADERS = {"强化符文", "海克斯强化", "海克斯强化符文", "强化符文调整"}

# 数值越小代表越强（削减冷却/承伤/消耗/升级所需层数 = 增强）
_LOWER_IS_BETTER_KWS = (
    "承受伤害", "所受伤害", "受到伤害", "冷却时间", "冷却", "充能时间",
    "法力消耗", "能量消耗", "生命值消耗", "间隔", "延迟", "复活时间",
    "每级", "所需", "需要", "要求", "阈值",
)
# 数值越大代表越强
_HIGHER_IS_BETTER_KWS = (
    "造成伤害", "伤害", "护盾", "治疗", "回复", "生命值", "护甲", "魔法抗性",
    "魔抗", "攻击力", "法术强度", "攻击速度", "攻速", "移动速度", "移速",
    "韧性", "技能急速", "急速", "暴击", "吸血", "穿透", "范围", "距离",
    "持续时间", "金币", "经验", "收益", "加成", "最大生命值", "基础攻击力百分比",
)

DIRECTION_CN = {
    "buff": "增强",
    "nerf": "削弱",
    "adjust": "调整",
    "new": "新增",
}

_NORM_RE = re.compile(r"[\s·•・:：!！?？,，.。'\"“”‘’【】\[\]()（）\-_—～~]+")
_PATCH_TITLE_RE = re.compile(r"(\d+\.\d+)\s*版本更新公告")
_ARROW_RE = re.compile(r"(?:⇒|→|->)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_TAG_RE = re.compile(r"<[^>]+>")


def _norm_key(text: str) -> str:
    return _NORM_RE.sub("", str(text or "")).lower()


def is_tft_announcement(title: str, lines: list[str]) -> bool:
    """严格识别《云顶之弈》公告（含标题未写云顶但正文首段标明云顶之弈的不停机热修）。"""
    t = str(title or "")
    if "云顶之弈" in t or "金铲铲" in t:
        return True
    head = "\n".join(lines[:6])
    if "云顶之弈" in head:
        full = "\n".join(lines)
        if not any(k in full for k in ("海克斯大乱斗", "极地大乱斗", "召唤师峡谷")):
            return True
    return False


def extract_patch_version(title: str) -> str:
    m = _PATCH_TITLE_RE.search(str(title or ""))
    return m.group(1) if m else ""


def html_to_lines(raw_html: str) -> list[str]:
    if not raw_html:
        return []
    # 将块级标签转为换行，保留行结构；合并行内强调/span 拆碎的「属性：旧值 ⇒ 新值」
    cleaned = re.sub(r"(?i)<(?:br\s*/?|/p|/div|/li|/h[1-6]|/tr)>", "\n", str(raw_html))
    cleaned = _TAG_RE.sub("", cleaned)
    cleaned = _html.unescape(cleaned)
    raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in cleaned.splitlines()]
    raw_lines = [ln for ln in raw_lines if ln and ln not in ("●", "·", "•")]
    # 修复极少数 HTML 把「：30% ⇒」与「60%」拆成两行的情况
    merged: list[str] = []
    for ln in raw_lines:
        if merged and (
            merged[-1].endswith(("⇒", "→", "：", ":"))
            or ln.startswith(("：", ":", "⇒", "→"))
        ):
            merged[-1] = f"{merged[-1]}{ln}"
        else:
            merged.append(ln)
    return merged


def _avg_numbers(segment: str) -> float | None:
    nums = [float(x) for x in _NUM_RE.findall(segment)]
    if not nums:
        return None
    return sum(nums) / len(nums)


def classify_direction(lines: list[str], *, is_new: bool = False) -> str:
    """根据数值变动行（旧值 ⇒ 新值）自动判断增强/削弱/调整/新增。"""
    if is_new:
        return "new"
    votes: set[str] = set()
    for ln in lines:
        parts = _ARROW_RE.split(ln, maxsplit=1)
        if len(parts) != 2:
            if any(k in ln for k in ("降低", "削弱", "减少", "下调")):
                votes.add("nerf")
            elif any(k in ln for k in ("提高", "增强", "提升", "增加", "上调")):
                votes.add("buff")
            continue
        left, right = parts[0], parts[1]
        # 左侧冒号前为指标名，冒号后为旧数值
        metric, _, old_seg = left.partition("：")
        if not old_seg:
            metric, _, old_seg = left.partition(":")
        if not old_seg:
            old_seg = left
            metric = left
        old_v = _avg_numbers(old_seg)
        new_v = _avg_numbers(right)
        if old_v is None or new_v is None or abs(new_v - old_v) < 1e-6:
            continue
        lower_better = any(kw in metric for kw in _LOWER_IS_BETTER_KWS)
        if lower_better:
            votes.add("buff" if new_v < old_v else "nerf")
        else:
            votes.add("buff" if new_v > old_v else "nerf")
    if votes == {"buff"}:
        return "buff"
    if votes == {"nerf"}:
        return "nerf"
    return "adjust"


def _compact_line(line: str, max_len: int = 38) -> str:
    s = re.sub(r"\s*([⇒→])\s*", "⇒", str(line or "").strip())
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s*：\s*", " ", s)
    s = re.sub(r"\s+", " ", s)
    if len(s) <= max_len:
        return s
    # 尽量保留 ⇒ 两侧的核心数值，并清理括号/加号残片（如 "120-140 (+70%..." → "120-140"）
    parts = _ARROW_RE.split(s, maxsplit=1)
    if len(parts) == 2:
        left, right = parts[0].strip(), parts[1].strip()
        left_short = re.split(r"\s*(?:\(|（|\+|到\s*\d)", left, maxsplit=1)[0].strip(" ,，(（")
        right_short = re.split(r"\s*(?:\(|（|\+|到\s*\d)", right, maxsplit=1)[0].strip(" ,，(（")
        cand = f"{left_short}⇒{right_short}"
        if left_short and right_short and len(cand) <= max_len:
            return cand
    return s[: max_len - 1] + "…"


def _summarize_lines(lines: list[str], *, is_new: bool = False) -> str:
    if is_new:
        first = lines[0] if lines else "本版本新增强化符文"
        return _compact_line(first, max_len=32)
    arrow_lines = [ln for ln in lines if _ARROW_RE.search(ln)]
    if arrow_lines:
        # 优先挑数值对比最清晰精炼的条款（避免长句描述把摘要撑爆）
        compacted = [_compact_line(x, max_len=32) for x in arrow_lines]
        compacted.sort(key=lambda s: (1 if "…" in s else 0, len(s)))
        best = compacted[:2]
        if len(best) == 2 and len(best[0]) + len(best[1]) + 3 <= 38:
            return f"{best[0]} · {best[1]}"
        return best[0]
    return _compact_line(lines[0], max_len=32) if lines else "数值调整"


def _build_hero_index(heroes: dict[str, dict]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for hid, h in (heroes or {}).items():
        if not isinstance(h, dict):
            continue
        sid = str(hid)
        name = str(h.get("name") or "").strip()
        nick = str(h.get("nick") or "").strip()
        for candidate in (name, f"{nick} {name}" if nick and name else "", f"{nick}{name}" if nick and name else ""):
            nk = _norm_key(candidate)
            if nk and nk not in idx:
                idx[nk] = sid
    return idx


def _build_augment_index(augments: dict[str, dict]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for aid, a in (augments or {}).items():
        if not isinstance(a, dict):
            continue
        sid = str(aid)
        name = str(a.get("name") or "").strip()
        nk = _norm_key(name)
        if nk and nk not in idx:
            idx[nk] = sid
    return idx


def _match_augment(raw_name: str, aug_idx: dict[str, str], *, exact_only: bool = False) -> str | None:
    nk = _norm_key(raw_name)
    if not nk:
        return None
    if nk in aug_idx:
        return aug_idx[nk]
    if exact_only:
        return None
    # 兼容官网把标点或空格写法略改（如「鼓声暴起 低音轰鸣」vs「鼓声暴起，低音轰鸣」）
    for k, aid in aug_idx.items():
        if len(k) >= 2 and (k == nk or (len(nk) >= 4 and (nk in k or k in nk))):
            return aid
    return None


def _extract_intro_hints(intro_lines: list[str], aug_idx: dict[str, str]) -> dict[str, str]:
    """从「海克斯大乱斗」导语（关于削弱 / 关于增强）提取官方定性方向作为兜底校验。"""
    hints: dict[str, str] = {}
    for ln in intro_lines:
        para_dir = None
        if ln.startswith("关于削弱") or ("削弱" in ln[:8] and "增强" not in ln[:12]):
            para_dir = "nerf"
        elif ln.startswith("关于增强") or ("增强" in ln[:8] and "削弱" not in ln[:12]):
            para_dir = "buff"
        for m in re.finditer(r"【([^】]{2,24})】", ln):
            aid = _match_augment(m.group(1), aug_idx, exact_only=True)
            if not aid:
                continue
            # 仅取所在单句（以句号/感叹号为界），避免下一句的「全面更新」串到前一句符文上
            sent_start = max(ln.rfind("。", 0, m.start()), ln.rfind("！", 0, m.start()), ln.rfind("!", 0, m.start())) + 1
            sent_ends = [pos for pos in (ln.find("。", m.end()), ln.find("！", m.end()), ln.find("!", m.end())) if pos != -1]
            sent_end = min(sent_ends) if sent_ends else len(ln)
            ctx = ln[sent_start:sent_end]
            if any(k in ctx for k in ("全面更新", "调整了", "重做")):
                hints[aid] = "adjust"
            elif any(k in ctx for k in ("削弱", "回调")):
                hints[aid] = "nerf"
            elif any(k in ctx for k in ("增强", "提升")):
                hints[aid] = "buff"
            elif para_dir:
                hints[aid] = para_dir
    return hints


def parse_aram_hex_patch_notes(
    title: str,
    created_at: str,
    lines: list[str],
    heroes: dict[str, dict],
    augments: dict[str, dict],
    *,
    doc_id: str = "",
    url: str = "",
) -> dict | None:
    """从官方版本公告文本行中，仅提取「海克斯大乱斗」专属的英雄平衡修正与强化符文改动。"""
    if not lines or is_tft_announcement(title, lines):
        return None

    patch = extract_patch_version(title)
    hero_idx = _build_hero_index(heroes)
    aug_idx = _build_augment_index(augments)

    # 定位「海克斯大乱斗」章节起点
    start_idx = None
    for i, ln in enumerate(lines):
        if ln in _ARAM_SECTION_HEADERS:
            start_idx = i + 1
            break
    # 不停机更新公告可能直接以「海克斯大乱斗」开头段呈现
    if start_idx is None:
        for i, ln in enumerate(lines):
            if "海克斯大乱斗" in ln and len(ln) <= 24:
                start_idx = i + 1
                break
    if start_idx is None:
        return None

    hero_entries: dict[str, dict[str, Any]] = {}
    aug_entries: dict[str, dict[str, Any]] = {}
    intro_lines: list[str] = []
    intro_hints: dict[str, str] = {}

    sub = None  # "hero" | "augment" | None
    cur_kind: str | None = None
    cur_id: str | None = None
    cur_name: str = ""
    cur_is_new: bool = False
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_kind, cur_id, cur_name, cur_is_new, cur_lines
        if not cur_kind or not cur_id or (not cur_lines and not cur_is_new):
            cur_kind = cur_id = None
            cur_name = ""
            cur_is_new = False
            cur_lines = []
            return
        direction = classify_direction(cur_lines, is_new=cur_is_new)
        if cur_kind == "augment" and not cur_is_new and cur_id in intro_hints:
            # 若官方导语明确指明了方向（如削弱/调整）而数值解析呈模糊或冲突，优先采信官方定性
            if direction == "adjust" or intro_hints[cur_id] == "adjust":
                direction = intro_hints[cur_id]
        dir_cn = DIRECTION_CN.get(direction, "调整")
        badge = f"{patch} {dir_cn}".strip() if patch else dir_cn
        entry = {
            "id": cur_id,
            "name": cur_name,
            "patch": patch,
            "scope": "aram_hex",
            "direction": direction,
            "direction_cn": dir_cn,
            "badge": badge,
            "short": _summarize_lines(cur_lines, is_new=cur_is_new),
            "lines": list(cur_lines),
            "published_at": created_at,
        }
        target = hero_entries if cur_kind == "hero" else aug_entries
        target[cur_id] = entry
        cur_kind = cur_id = None
        cur_name = ""
        cur_is_new = False
        cur_lines = []

    for ln in lines[start_idx:]:
        # 碰到非英雄/非符文子节即停止（如「赛季之星」「系统」「BUG修复」等）
        if ln in _HERO_SUBHEADERS:
            _flush()
            if intro_lines and not intro_hints:
                intro_hints = _extract_intro_hints(intro_lines, aug_idx)
            sub = "hero"
            continue
        if ln in _AUG_SUBHEADERS:
            _flush()
            if intro_lines and not intro_hints:
                intro_hints = _extract_intro_hints(intro_lines, aug_idx)
            sub = "augment"
            continue
        if ln in _STOP_SUBSECTIONS:
            _flush()
            # 赛季之星 / 系统 / BUG修复 都在海斗英雄和强化符文之后；遇到即结束扫描
            if sub in ("hero", "augment"):
                break
            sub = None
            continue
        if sub is None:
            intro_lines.append(ln)
            continue

        if sub == "hero":
            # 英雄行特征：不含冒号和箭头，且能精确匹配英雄名
            if "：" not in ln and ":" not in ln and not _ARROW_RE.search(ln) and len(ln) <= 20:
                hid = hero_idx.get(_norm_key(ln))
                if hid:
                    _flush()
                    cur_kind = "hero"
                    cur_id = hid
                    cur_name = str((heroes.get(hid) or {}).get("name") or ln)
                    cur_is_new = False
                    cur_lines = []
                    continue
            if cur_kind == "hero":
                if _ARROW_RE.search(ln) or "：" in ln or ":" in ln:
                    cur_lines.append(ln)

        elif sub == "augment":
            # 强化符文标题行：支持本身含冒号的符文名（如「升级：焚天」「任务：钢化你心」），
            # 以及「新增 <符文名>」前缀；但排除「新增 效果：...」等说明行与带箭头的数值行。
            if not _ARROW_RE.search(ln) and len(ln) <= 28:
                has_colon = ("：" in ln or ":" in ln)
                is_new = False
                cand = ln
                if cand.startswith("新增") and not cand.startswith(("新增效果", "新增 效果")):
                    is_new = True
                    cand = cand[2:].strip(" ：:　")
                aid = _match_augment(cand, aug_idx, exact_only=has_colon)
                if aid or (is_new and not has_colon):
                    _flush()
                    cur_kind = "augment"
                    cur_id = aid or f"name:{_norm_key(cand)}"
                    cur_name = str((augments.get(aid) or {}).get("name") or cand) if aid else cand
                    cur_is_new = is_new
                    cur_lines = []
                    continue
            if cur_kind == "augment":
                cur_lines.append(ln)

    _flush()
    if not hero_entries and not aug_entries:
        return None
    return {
        "schema_version": 1,
        "patch": patch,
        "title": title,
        "doc_id": str(doc_id or ""),
        "url": str(url or ""),
        "published_at": created_at,
        "fetched_at": int(time.time()),
        "scope": "aram_hex",
        "heroes": hero_entries,
        "augments": aug_entries,
    }


def _parse_patch_tuple(patch: str | None) -> tuple[int, int] | None:
    m = re.search(r"(\d+)\.(\d+)", str(patch or ""))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _patch_newer(note_patch: str | None, data_patch: str | None) -> bool:
    """判断公告版本是否严格新于统计数据版本（兼容国服 26.23 ↔ 数据集 16.23 同 minor 版本号映射）。"""
    np = _parse_patch_tuple(note_patch)
    dp = _parse_patch_tuple(data_patch)
    if not np or not dp:
        return False
    # 国服 2026 赛季公告写 26.x，而拳头客户端构建号写 16.x（差值正好为 10）
    n_major = np[0] - 10 if (np[0] >= 25 and dp[0] < 20 and np[0] - dp[0] >= 9) else np[0]
    return (n_major, np[1]) > dp


def _parse_dt(text: str | None) -> datetime | None:
    s = str(text or "").strip()
    if not s:
        return None
    for candidate in (s.replace("Z", "+00:00"), s[:19].replace(" ", "T")):
        try:
            dt = datetime.fromisoformat(candidate)
            return dt.replace(tzinfo=None)
        except ValueError:
            continue
    return None


def compute_stats_lag(patch_doc: dict | None, store_status: dict | None) -> tuple[bool, str]:
    """判定当前统计数据是否落后于最新海克斯大乱斗版本公告/热修。"""
    if not isinstance(patch_doc, dict) or not patch_doc.get("patch"):
        return False, ""
    st = store_status or {}
    note_patch = str(patch_doc.get("patch") or "")
    data_patch = str(st.get("dataset_patch") or "")
    if data_patch and _patch_newer(note_patch, data_patch):
        return True, f"官方已更新 {note_patch}，统计数据仍在 {data_patch}，胜率可能滞后"

    pub_dt = _parse_dt(patch_doc.get("published_at"))
    win = st.get("dataset_window") if isinstance(st.get("dataset_window"), dict) else {}
    end_dt = _parse_dt(win.get("end_exclusive") or st.get("dataset_snapshot"))
    start_dt = _parse_dt(win.get("start"))
    if pub_dt and end_dt:
        if pub_dt > end_dt:
            return True, f"{note_patch} 公告晚于统计截止时间，胜率数据同步有延迟"
        if start_dt and start_dt <= pub_dt <= end_dt:
            return True, f"统计样本跨 {note_patch} 改动前后，胜率尚未完全反映本次调整"
    return False, ""


def fetch_latest_aram_patch_notes(
    heroes: dict[str, dict],
    augments: dict[str, dict],
    *,
    timeout: float = 8.0,
) -> dict | None:
    """从腾讯国服官方公告接口拉取最新含「海克斯大乱斗」专属改动的版本公告。"""
    candidates: list[dict] = []
    seen_ids: set[str] = set()
    for target, num in ((23, 25), (24, 20)):
        try:
            resp = http.get_json(LIST_URL.format(num=num, target=target), referer=REFERER, timeout=timeout)
        except Exception as e:
            log.debug("拉取国服公告列表(target=%s)失败：%s", target, e)
            continue
        rows = ((resp or {}).get("data") or {}).get("result") or []
        for item in rows:
            if not isinstance(item, dict):
                continue
            nid = str(item.get("iNewsId") or "").strip()
            title = str(item.get("sTitle") or "").strip()
            if not nid or nid in seen_ids:
                continue
            if "云顶之弈" in title or "金铲铲" in title:
                continue
            if _PATCH_TITLE_RE.search(title) or ("不停机更新" in title) or ("海克斯大乱斗" in title):
                seen_ids.add(nid)
                candidates.append(item)

    # 优先最新「XX.YY版本更新公告」（含完整海斗专属章节），其次最新非 TFT 不停机热修
    def _sort_key(it: dict) -> tuple[int, str]:
        is_major = 1 if _PATCH_TITLE_RE.search(str(it.get("sTitle") or "")) else 0
        return (is_major, str(it.get("sCreated") or ""))

    candidates.sort(key=_sort_key, reverse=True)

    for item in candidates[:8]:
        nid = str(item.get("iNewsId") or "")
        title = str(item.get("sTitle") or "")
        created = str(item.get("sCreated") or "")
        redirect = str(item.get("sRedirectURL") or "")
        # 若重定向链接指向 /410/<real_id>.html，优先按真实文档 ID 取正文
        m_real = re.search(r"/(\d+)\.html", redirect)
        doc_id = m_real.group(1) if m_real else nid
        body_html = ""
        try:
            raw = http.get(DETAIL_URL.format(docid=doc_id), referer=REFERER, timeout=timeout).content.decode("utf-8", "replace")
            brace = raw.find("{")
            if brace >= 0:
                obj = json.loads(raw[brace:].rstrip("; \r\n"))
                msg = obj.get("msg") if isinstance(obj, dict) else {}
                if isinstance(msg, dict):
                    body_html = str(msg.get("sContent") or "")
                    title = str(msg.get("sTitle") or title)
                    created = str(msg.get("sCreated") or created)
                    redirect = str(msg.get("sRedirectURL") or redirect)
        except Exception as e:
            log.debug("拉取国服公告正文(%s)失败：%s", doc_id, e)
        if not body_html and redirect.startswith("http"):
            try:
                body_html = http.get(redirect, referer=REFERER, timeout=timeout).content.decode("utf-8", "replace")
            except Exception as e:
                log.debug("拉取国服公告跳转页(%s)失败：%s", redirect, e)
        lines = html_to_lines(body_html)
        parsed = parse_aram_hex_patch_notes(
            title,
            created,
            lines,
            heroes,
            augments,
            doc_id=doc_id,
            url=redirect or f"https://lol.qq.com/news/detail.shtml?docid={doc_id}",
        )
        if parsed:
            return parsed
    return None


class PatchNotesStore:
    """海克斯大乱斗版本公告本地缓存与只读查询服务（全内存 O(1) 查询）。"""

    def __init__(self, cache_path: Path, bundled_path: Path = BUNDLED_PATH):
        self.cache_path = Path(cache_path)
        self.bundled_path = Path(bundled_path)
        self._lock = threading.RLock()
        self._doc: dict = self._load_initial()

    def _read_file(self, path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and (data.get("heroes") or data.get("augments")):
            return data
        return None

    def _load_initial(self) -> dict:
        cached = self._read_file(self.cache_path)
        bundled = self._read_file(self.bundled_path)
        if cached and bundled:
            # 哪个公告发布时间更新就优先用哪份
            if str(bundled.get("published_at") or "") > str(cached.get("published_at") or ""):
                return bundled
            return cached
        return cached or bundled or {}

    def set_document(self, doc: dict | None, *, persist: bool = False) -> None:
        with self._lock:
            self._doc = dict(doc) if isinstance(doc, dict) else {}
            if persist and self._doc:
                try:
                    atomic_write_text(self.cache_path, json.dumps(self._doc, ensure_ascii=False, indent=1))
                except OSError as e:
                    log.debug("写入版本公告缓存失败：%s", e)

    def refresh(self, heroes: dict[str, dict], augments: dict[str, dict], *, force: bool = False) -> bool:
        with self._lock:
            fetched_at = float(self._doc.get("fetched_at") or 0)
            if not force and fetched_at > 0 and (time.time() - fetched_at) < REFRESH_INTERVAL_S:
                return False
        doc = fetch_latest_aram_patch_notes(heroes, augments)
        if not doc:
            return False
        self.set_document(doc, persist=True)
        log.info(
            "已更新海克斯大乱斗版本公告：%s（英雄修正 %d 条，强化符文改动 %d 条）",
            doc.get("patch") or doc.get("title") or "?",
            len(doc.get("heroes") or {}),
            len(doc.get("augments") or {}),
        )
        return True

    def meta(self, store_status: dict | None = None) -> dict:
        with self._lock:
            doc = self._doc
        if not doc:
            return {}
        lag, reason = compute_stats_lag(doc, store_status)
        return {
            "patch": str(doc.get("patch") or ""),
            "title": str(doc.get("title") or ""),
            "published_at": str(doc.get("published_at") or ""),
            "url": str(doc.get("url") or ""),
            "stats_lag": lag,
            "stats_lag_reason": reason,
            "hero_count": len(doc.get("heroes") or {}),
            "augment_count": len(doc.get("augments") or {}),
        }

    def hero_note(self, hero_id: str | None, store_status: dict | None = None) -> dict | None:
        if not hero_id:
            return None
        with self._lock:
            doc = self._doc
            raw = (doc.get("heroes") or {}).get(str(hero_id))
        if not isinstance(raw, dict):
            return None
        lag, reason = compute_stats_lag(doc, store_status)
        return {**raw, "stats_lag": lag, "stats_lag_reason": reason, "url": str(doc.get("url") or "")}

    def augment_note(self, augment_id: str | None, store_status: dict | None = None, *, name: str = "") -> dict | None:
        if not augment_id and not name:
            return None
        with self._lock:
            doc = self._doc
            augs = doc.get("augments") or {}
            raw = augs.get(str(augment_id)) if augment_id else None
            if raw is None and name:
                nk = _norm_key(name)
                raw = augs.get(f"name:{nk}")
                if raw is None:
                    for item in augs.values():
                        if isinstance(item, dict) and _norm_key(item.get("name") or "") == nk:
                            raw = item
                            break
        if not isinstance(raw, dict):
            return None
        lag, reason = compute_stats_lag(doc, store_status)
        return {**raw, "stats_lag": lag, "stats_lag_reason": reason, "url": str(doc.get("url") or "")}
