"""P1-6 至 P1-11 回归测试（对应 docs/DELIVERY_NEXT_PHASE.md 审查交付清单）。

覆盖：
- P1-6: test_loading_runtime_ocr_fallback_only_reads_missing_slots
- P1-7: test_scoreboard_identity_change_does_not_misattribute_items_or_kda
- P1-8: test_rescan_teammates_does_not_double_count_met_count
- P1-9: test_external_teammate_summary_failure_backoff_and_manual_force_bypass
- P1-10: test_preview_server_does_not_modify_real_user_config
- P1-11: test_mirror_data_stale_pack_removal_validation_and_index_filtering
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import cv2
import numpy as np

from lolhex import teammate_profile
from lolhex.config import Settings
from lolhex.data.public import unpack
from lolhex.engine import Engine
from lolhex.vision import capture, loading, ocr, portraits, scoreboard as sb_mod, shop, window
from lolhex.vision.ocr import TextLine
from scripts.mirror_data import sync_mirror
from scripts.preview_server import create_preview_engine


def _paste_resolved(canvas: np.ndarray, icon: np.ndarray, rel_box: tuple[float, float, float, float]) -> None:
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = shop.resolve_box(rel_box, w, h, anchor="center")
    canvas[y0:y1, x0:x1] = cv2.resize(icon, (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)


# ==================== P1-6：运行时接入加载页名称 OCR 兜底 ====================


def test_loading_runtime_ocr_fallback_only_reads_missing_slots(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("103")
    bundled_h = portraits.hero_icons()
    ids = ["99", "63", "134", "516", "51"]
    bank_icons = {
        hid: cv2.imdecode(np.frombuffer(bundled_h[eng.store.heroes[hid]["alias"]], np.uint8), cv2.IMREAD_COLOR)
        for hid in ids
    }
    eng._icon_bank = portraits.IconBank(bank_icons)

    # 仅粘贴 0/2/3/4 号槽位头像；1 号槽位（布兰德 63）头像留空，但在名称区域画出高对比度纹理模拟文字
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for idx in (0, 2, 3, 4):
        _paste_resolved(frame, bank_icons[ids[idx]], loading.ENEMY_PORTRAITS[idx])
    nx0, ny0, nx1, ny1 = shop.resolve_box(loading.ENEMY_NAMES[1], 1920, 1080, anchor="center")
    frame[ny0:ny1, nx0:nx1] = 20
    frame[ny0 + 8 : ny1 - 8, nx0 + 16 : nx1 - 16] = 235

    ocr_calls = []

    class _FakeOCR:
        def recognize(self, crop):
            ocr_calls.append(crop.shape)
            return ("复仇焰魂", 0.92)  # 63 的称号/别名

    monkeypatch.setattr(ocr.OCR, "get", classmethod(lambda cls: _FakeOCR()))
    monkeypatch.setattr(capture, "grab", lambda rect, mask=True: frame)

    rect = window.Rect(0, 0, 1920, 1080)
    eng._last_aux_scan = 0.0
    eng._aux_ingame_tick(rect)
    # 第 1 帧只对缺失的 1 号槽位调了 1 次 OCR（其他 4 个头像已命中，不调用 OCR）
    assert len(ocr_calls) == 1
    assert eng.snapshot()["enemies"] is None

    eng._last_aux_scan = 0.0
    eng._aux_ingame_tick(rect)
    assert len(ocr_calls) == 2
    enemies = eng.snapshot()["enemies"]
    assert enemies is not None and enemies["source"] == "loading_ocr"
    assert [h["hero_id"] for h in enemies["heroes"]] == ids
    eng.stop()


# ==================== P1-7：记分板身份变化时避免错配装备和 KDA ====================


def test_scoreboard_identity_change_does_not_misattribute_items_or_kda():
    tracker = sb_mod.ScoreboardTracker(identity_confirm_frames=2)

    # 第 1 帧：0 号槽位识别为李青(64)，携带幽梦(3142)与 11/2/5（高威胁）
    s1 = tracker.observe({
        "open": True,
        "allies": [],
        "enemies": [{
            "slot": 0,
            "hero_id": "64",
            "hero_score": 0.86,
            "items": ["3142"],
            "kda": [11, 2, 5],
            "kills": 11,
            "deaths": 2,
            "assists": 5,
            "threat_score": 14.0,
            "fed": True,
        }],
    })
    assert s1 is not None
    r1 = s1["enemies"][0]
    assert r1["hero_id"] == "64" and r1["items"] == ["3142"] and r1["kda"] == [11, 2, 5]
    assert r1["identity_confirmed"] is True and r1["items_confirmed"] is True and r1["kda_confirmed"] is True

    # 低分冲突帧（score <= 0.86）：完全忽略，旧英雄的装备与 KDA 均不被污染
    s_low = tracker.observe({
        "open": True,
        "allies": [],
        "enemies": [{
            "slot": 0,
            "hero_id": "99",
            "hero_score": 0.80,
            "items": ["2503"],
            "kda": [0, 5, 1],
        }],
    })
    r_low = s_low["enemies"][0]
    assert r_low["hero_id"] == "64" and r_low["items"] == ["3142"] and r_low["kda"] == [11, 2, 5]

    # 高分新身份第 1 帧（拉克丝 99，score 0.94）：新装备 2503 和 KDA 1/4/2 先暂存在 pending_identity，绝不合并到李青 64 上
    s2 = tracker.observe({
        "open": True,
        "allies": [],
        "enemies": [{
            "slot": 0,
            "hero_id": "99",
            "hero_score": 0.94,
            "items": ["2503"],
            "kda": [1, 4, 2],
        }],
    })
    r2 = s2["enemies"][0]
    assert r2["hero_id"] == "64"
    assert r2["items"] == ["3142"]
    assert r2["kda"] == [11, 2, 5]
    assert r2["fed"] is True
    assert r2["pending_identity"] is not None
    assert r2["pending_identity"]["hero_id"] == "99"
    assert r2["pending_identity"]["items"] == ["2503"]
    assert r2["pending_identity"]["kda"] == [1, 4, 2]

    # 高分新身份第 2 帧连续确认：整体切换到拉克丝 99，且只保留新英雄自己的装备与 KDA（彻底清除旧英雄的 3142 与 fed=True）
    s3 = tracker.observe({
        "open": True,
        "allies": [],
        "enemies": [{
            "slot": 0,
            "hero_id": "99",
            "hero_score": 0.95,
            "items": ["2503", "4645"],
            "kda": [2, 4, 3],
        }],
    })
    r3 = s3["enemies"][0]
    assert r3["hero_id"] == "99"
    assert r3["items"] == ["2503", "4645"]
    assert "3142" not in r3["items"]
    assert r3["kda"] == [2, 4, 3]
    assert r3["fed"] is False
    assert r3["pending_identity"] is None


# ==================== P1-8：队友重新扫描不重复累计同队次数 ====================


def test_rescan_teammates_does_not_double_count_met_count(tmp_path):
    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    img = np.zeros((1080, 1920, 3), np.uint8)
    lines = [
        TextLine("暗影岛茶话会#5120 加入了房间", 0.96, (0, 0, 100, 20)),
        TextLine("大乱斗只玩软辅#8842 加入了大厅", 0.95, (0, 22, 100, 42)),
    ]

    mates1, _ = eng.scan_teammates(img, detect=lambda _c: lines)
    assert mates1[0]["met_count"] == 1
    assert eng._notebook().get("暗影岛茶话会#5120")["met_count"] == 1

    # 同一局内反复点击「重新扫描队友」，同队次数绝不能重复累加
    for _ in range(3):
        eng.rescan_teammates()
        mates_again, _ = eng.scan_teammates(img, detect=lambda _c: lines)
        assert mates_again[0]["met_count"] == 1
        assert eng._notebook().get("暗影岛茶话会#5120")["met_count"] == 1

    # 对局结束切入新对局 session 后，再次遇到同一队友才正常 +1
    eng._on_game_end()
    mates_next, _ = eng.scan_teammates(img, detect=lambda _c: lines)
    assert mates_next[0]["met_count"] == 2
    assert eng._notebook().get("暗影岛茶话会#5120")["met_count"] == 2
    eng.stop()


# ==================== P1-9：外部队友查询增加失败退避与手动强制绕过 ====================


def test_external_teammate_summary_failure_backoff_and_manual_force_bypass(tmp_path, monkeypatch):
    eng = Engine(Settings(check_data_updates=False, teammate_api_url="http://127.0.0.1:9999/api"), home=tmp_path)
    mates = [{"raw_name": "测试队友#1001", "confidence": 0.96, "frames": 2, "uncertain": False}]
    eng._set(phase="client", champ_select={"bench": [], "team": [], "teammates": mates, "teammates_status": "cached"})

    calls: list[str] = []
    mode = {"fail": True}

    def fake_fetch(rid, endpoint, token="", timeout=4.0):
        calls.append(rid)
        if mode["fail"]:
            return None
        return teammate_profile.normalize_summary(rid, {"games": 20, "win_rate": 0.65, "kda": 4.2})

    monkeypatch.setattr(teammate_profile, "fetch_external_summary", fake_fetch)

    def _wait_idle():
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if not eng._teammate_fetching:
                return
            time.sleep(0.01)
        raise AssertionError("teammate summary worker did not finish in time")

    # 1) 首次查询失败：记录 retries=1 与退避时间
    assert eng._schedule_teammate_summaries(mates) is True
    _wait_idle()
    assert len(calls) == 1
    fail1 = eng._teammate_failures.get("测试队友#1001")
    assert fail1 is not None and fail1["retries"] == 1 and fail1["backoff_s"] >= 15.0

    # 2) 退避窗口内反复调度（模拟 scan_teammates 每帧触发）→ 零额外请求
    for _ in range(5):
        eng._schedule_teammate_summaries(mates, now=fail1["failed_at"] + 1.0)
    assert len(calls) == 1

    # 3) 超过退避窗口后自动重试 1 次，再次失败则退避翻倍（retries=2）
    eng._schedule_teammate_summaries(mates, now=fail1["next_retry_at"] + 0.1)
    _wait_idle()
    assert len(calls) == 2
    fail2 = eng._teammate_failures.get("测试队友#1001")
    assert fail2 is not None and fail2["retries"] == 2 and fail2["backoff_s"] > fail1["backoff_s"]

    # 4) 用户主动点击「手动查战绩」→ force=True 绕过退避立即查询，成功后清除失败记录并写入摘要
    mode["fail"] = False
    assert eng.refresh_teammate_summaries(force=True) is True
    _wait_idle()
    assert len(calls) == 3
    assert "测试队友#1001" not in eng._teammate_failures
    assert eng._notebook().get_cached_summary("测试队友#1001") is not None
    eng.stop()


# ==================== P1-10：预览服务不能修改真实用户配置 ====================


def test_preview_server_does_not_modify_real_user_config(tmp_path, monkeypatch):
    real_home = tmp_path / "real_app_home"
    real_home.mkdir(parents=True, exist_ok=True)
    real_cfg = real_home / "config.json"
    real_cfg.write_text(json.dumps({"data_band": "", "theme_mode": "dark"}, ensure_ascii=False), encoding="utf-8")
    before_text = real_cfg.read_text(encoding="utf-8")

    monkeypatch.setenv("ARAMHEX_HOME", str(real_home))
    preview_home = tmp_path / "preview_tmp"
    preview_home.mkdir(parents=True, exist_ok=True)

    eng = create_preview_engine(preview_home)
    try:
        eng.set_band("high")
        assert eng.settings.data_band == "high"
        assert eng.settings.save() is True
    finally:
        eng.stop()

    # 真实用户配置必须纹丝不动，且预览目录也不应意外写盘
    assert real_cfg.read_text(encoding="utf-8") == before_text
    assert not (preview_home / "config.json").exists()


# ==================== P1-11：数据镜像旧 pack 与 index.json 一致性 ====================


def _build_source_dataset(
    root: Path,
    *,
    patch: str,
    mode: str = "normal",
    seq: int = 1,
    win_rate: float = 0.52,
    corrupt_file: bool = False,
) -> dict:
    rel_path = f"patches/{patch}/{mode}"
    ds_dir = root / rel_path
    ds_dir.mkdir(parents=True, exist_ok=True)
    meta = {"patch": patch, "mode": mode, "mode_label": "常规" if mode == "normal" else mode}
    heroes = {"103": {"games": 10000, "wins": int(10000 * win_rate), "win_rate": win_rate}}
    augs = {"103": {"1156": {"games": 1000, "wins": 560, "win_rate": 0.56, "low_sample": False}}}
    files = {}
    for name, obj in (("meta.json", meta), ("heroes.json", heroes), ("hero_augments.json", augs)):
        body = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")
        (ds_dir / name).write_bytes(body)
        files[name] = {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
    if corrupt_file:
        # 故意篡改文件内容使 SHA-256 校验失败
        (ds_dir / "heroes.json").write_bytes(b"{\"corrupted\": true}\n")
    manifest = {
        "schema_version": 1,
        "patch": patch,
        "mode": mode,
        "mode_label": meta["mode_label"],
        "path": rel_path,
        "seq": seq,
        "snapshot_at": f"2026-12-01T0{seq}:00:00+08:00",
        "bands": False,
        "files": files,
    }
    return manifest


def test_mirror_data_stale_pack_removal_validation_and_index_filtering(tmp_path):
    src = tmp_path / "src"
    mirror_dir = tmp_path / "mirror"

    # 1) 同步 v1（带 pack）
    m_v1 = _build_source_dataset(src, patch="16.99", mode="normal", seq=1, win_rate=0.52)
    (src / "latest.json").write_text(json.dumps(m_v1, ensure_ascii=False, indent=1), encoding="utf-8")
    r1 = sync_mirror(mirror_dir, local_from=src, build_pack=True)
    assert r1["updated"] is True
    pack_path = mirror_dir / "patches/16.99/normal.pack.xz"
    assert pack_path.is_file()
    v1_pack_bytes = pack_path.read_bytes()

    # 2) --no-pack 同步 v2（同一 path 下新 seq=2）→ 必须删除旧 v1 pack，不能残留
    m_v2 = _build_source_dataset(src, patch="16.99", mode="normal", seq=2, win_rate=0.55)
    (src / "latest.json").write_text(json.dumps(m_v2, ensure_ascii=False, indent=1), encoding="utf-8")
    r2 = sync_mirror(mirror_dir, local_from=src, build_pack=False)
    assert r2["updated"] is True
    assert not pack_path.exists()

    # 3) 即使手动残留旧 v1 pack 到磁盘，正常带 pack 同步 v2 时必须校验 pack 与当前 manifest 一致并重建
    pack_path.write_bytes(v1_pack_bytes)
    r3 = sync_mirror(mirror_dir, local_from=src, build_pack=True)
    assert r3["updated"] is True
    unpacked_v2 = unpack(pack_path.read_bytes())
    assert hashlib.sha256(unpacked_v2["heroes.json"]).hexdigest() == m_v2["files"]["heroes.json"]["sha256"]

    # 再次带 pack 同步 v2（pack 与 manifest 完全一致）→ 幂等跳过
    r4 = sync_mirror(mirror_dir, local_from=src, build_pack=True)
    assert r4["updated"] is False

    # 4) index.json 一致性：上游包含 normal + event_ok + event_broken（损坏）
    m_ev_ok = _build_source_dataset(src, patch="16.99", mode="first_prismatic", seq=1, win_rate=0.53)
    m_ev_bad = _build_source_dataset(src, patch="16.99", mode="broken_event", seq=1, win_rate=0.50, corrupt_file=True)
    (src / "index.json").write_text(
        json.dumps({"schema_version": 1, "datasets": [m_v2, m_ev_ok, m_ev_bad]}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    # 未开 --include-events：镜像 index.json 只能包含已同步的 normal，不得宣传活动数据集
    sync_mirror(mirror_dir, local_from=src, build_pack=True, include_events=False)
    idx_no_ev = json.loads((mirror_dir / "index.json").read_text(encoding="utf-8"))
    assert [d["path"] for d in idx_no_ev["datasets"]] == ["patches/16.99/normal"]

    # 开启 --include-events：仅通过校验的 event_ok 进入镜像 index.json，损坏的 broken_event 不得出现
    sync_mirror(mirror_dir, local_from=src, build_pack=True, include_events=True)
    idx_with_ev = json.loads((mirror_dir / "index.json").read_text(encoding="utf-8"))
    assert [d["path"] for d in idx_with_ev["datasets"]] == [
        "patches/16.99/normal",
        "patches/16.99/first_prismatic",
    ]


# ==================== 实机反馈回归：大乱斗装备 ID 保留、底部栏角标容错、商店动态金边对齐与暗地面拒检 ====================


def test_item_bank_prefers_aram_metadata_ids_and_advances_after_hubris(tmp_path):
    """Engine._ensure_item_bank 必须优先保留大乱斗 item_metadata 中的专属 ID（如 126697 狂妄 / 123430 毁坏仪式）。"""
    import base64

    import cv2
    import numpy as np

    from lolhex.data.icons import bundled_icons
    from lolhex.vision import shop as shop_mod

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    eng.set_hero("904")  # 亚恒：核心 #1 狂妄 (126697) → #2 死亡之舞 (6333)
    bank = eng._ensure_item_bank()
    assert bank is not None
    assert "126697" in bank.ids
    assert "123430" in bank.ids
    assert "124011" in bank.ids
    assert "8010" in bank.ids

    raw_items = bundled_icons().get("item") or {}
    hubris = cv2.imdecode(np.frombuffer(base64.b64decode(raw_items["126697"]), np.uint8), cv2.IMREAD_COLOR)
    m = bank.classify(hubris)
    assert m.sure and m.item_id == "126697"

    # 模拟底部栏带冷却/层数数字遮罩（仍需通过 overlay_fallback 高领先差兜底命中）
    overlaid = hubris.copy()
    cv2.putText(overlaid, "5", (18, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3)
    m_ov = bank.classify(overlaid, overlay_fallback=True)
    assert m_ov.sure and m_ov.item_id == "126697"

    # 已出狂妄后自动推进到核心 #2（不再停留在 #1，兼容版本统计数据更新后 #2 装备变动）
    rec = eng.shop_recommendations("904", owned_items=["3177", "126697"])
    assert rec is not None
    assert rec["build_stage"] == "core_2"
    expected_core2 = next(k for k, pos in rec["core_order"].items() if pos == 2)
    assert expected_core2 != "126697"
    assert rec["next_recommended_id"] == expected_core2

    # 即使传入旧峡谷 ID 6697 或女神泪进化体 3042，也按同源等价识别为已购
    rec_alias = eng.shop_recommendations("904", owned_items=["6697"])
    assert rec_alias is not None and rec_alias["build_stage"] == "core_2"
    eng.stop()


def test_shop_dynamic_offset_alignment_and_dark_ground_rejection():
    """商店被拖离默认位置时 detect_shop_offset 应准确对齐金边；关店后暗灰战局地面不得误过顶栏门控。"""
    import numpy as np

    from lolhex.vision import shop as shop_mod

    # 1) 模拟向左拖动 68px、向上 2px 的商店金边
    canvas = np.full((1080, 1920, 3), (30, 26, 22), np.uint8)
    x_l, y_t = 340, 76
    x_r, y_b = x_l + 1042, y_t + 700
    gold = (35, 110, 145)
    canvas[y_t : y_t + 3, x_l:x_r] = gold
    canvas[y_t:y_b, x_l : x_l + 3] = gold
    canvas[y_t:y_b, x_r - 3 : x_r] = gold
    dx, dy = shop_mod.detect_shop_offset(canvas)
    assert abs(dx - (x_l - shop_mod.SHOP_REF_X)) <= 4.0
    assert abs(dy - (y_t - shop_mod.SHOP_REF_Y)) <= 4.0

    shifted = shop_mod.shift_layout(shop_mod.DEFAULT_LAYOUT, dx, dy)
    # 刺客（idx=4）中心应跟随左金边同步左移 ~68px，而底部装备栏坐标保持不动
    orig_cx = (shop_mod.DEFAULT_LAYOUT.category_boxes[4][0] + shop_mod.DEFAULT_LAYOUT.category_boxes[4][2]) * 0.5 * 1920
    new_cx = (shifted.category_boxes[4][0] + shifted.category_boxes[4][2]) * 0.5 * 1920
    assert abs((new_cx - orig_cx) - dx) <= 1.0
    assert shifted.inventory_boxes == shop_mod.DEFAULT_LAYOUT.inventory_boxes

    # 2) 大乱斗暗灰带纹理战斗地面（B-R≈11, std≈14, mad≈6）必须拒绝；真实深青蓝顶栏（B-R≈30, mad≈2）必须放行
    rng = np.random.default_rng(42)
    ground = np.clip(
        np.array([35, 30, 24], dtype=np.int16) + rng.integers(-18, 19, size=(54, 600, 3)),
        0,
        255,
    ).astype(np.uint8)
    assert shop_mod.looks_like_shop_chrome_crop(ground) is False

    real_shop_hdr = np.clip(
        np.array([34, 24, 3], dtype=np.int16) + rng.integers(-3, 4, size=(54, 600, 3)),
        0,
        255,
    ).astype(np.uint8)
    assert shop_mod.looks_like_shop_chrome_crop(real_shop_hdr) is True


def test_loading_skin_name_parser_and_red_blue_side_detection(tmp_path):
    """加载页应正确解析皮肤前缀、单字英雄名与默认称号，并根据金色己方名自动判定蓝/红方敌我。"""
    import numpy as np

    from lolhex.vision import loading, shop as shop_mod

    eng = Engine(Settings(check_data_updates=False), home=tmp_path)
    cases = {
        "暴走萝莉": "222",
        "造物主维克托": "112",
        "至高君王玛尔扎哈": "90",
        "丧尸布兰德": "63",
        "陆地王者4WD 布里茨": "53",
        "十五周年纪念 希维尔": "15",
        "源计划：林易": "11",
        "黑夜使者 厄斐琉斯": "523",
        "异画师": "910",
        "银河魔装机神希瓦娜": "102",
    }
    for raw_txt, expected_hid in cases.items():
        assert eng._resolve_loading_hero_text(raw_txt) == expected_hid

    # 模拟红方加载页：金色玩家名位于下排槽位 2 → 下排为我方、上排为敌方
    frame = np.full((1080, 1920, 3), (45, 45, 45), np.uint8)
    for box in (*loading.TOP_INFO_BARS, *loading.BOT_INFO_BARS):
        x0, y0, x1, y1 = shop_mod.resolve_box(box, 1920, 1080, anchor="center")
        frame[y0:y1, x0:x1] = (15, 15, 18)
    for idx, box in enumerate((*loading.TOP_PLAYER_NAMES, *loading.BOT_PLAYER_NAMES)):
        x0, y0, x1, y1 = shop_mod.resolve_box(box, 1920, 1080, anchor="center")
        color = (40, 190, 235) if idx == 7 else (230, 230, 230)  # 下排 slot 2 为金色己方名
        frame[y0 + 8 : y0 + 20, x0 + 25 : x0 + 145] = color

    assert loading.looks_like_loading_screen(frame) is True
    assert loading.detect_self_card(frame) == ("bottom", 2)

    top_ids = ["15", "11", "523", "910", "102"]
    bot_ids = ["222", "112", "90", "63", "53"]
    seq = iter(top_ids + bot_ids)
    res = loading.read_loading_screen(frame, None, lambda _c: (next(seq), 0.99))
    assert res["self_side"] == "bottom"
    assert res["self_hero_id"] == "90"
    assert [s["hero_id"] for s in res["enemies"]] == top_ids
    assert [s["hero_id"] for s in res["allies"]] == bot_ids
    eng.stop()


def test_inventory_tracker_protects_occluded_cooldown_slot_and_drops_truly_empty():
    """主动装备进入冷却/死亡灰化（槽位非空但未识别）时绝不能把已确认成装删掉回退到 #1；真正卖掉变空格后才移除。"""
    from lolhex.vision.protocol import InventoryTracker

    tr = InventoryTracker(confirm_frames=2)
    # 1) 确认已出：守护者之刃(3177)、死亡之舞(6333)、贪欲九头蛇(3074)
    s1 = tr.observe(
        ["3177", "6333", "3074"],
        slot_items={0: "3177", 1: "6333", 2: "3074"},
        occluded_slots=[],
    )
    assert s1["confirmed"] == ["3177", "6333", "3074"]

    # 2) 连续 5 帧槽位 2（贪欲九头蛇）进入主动冷却倒计时：slot_items 缺 2，但 2 在 occluded_slots（非空格）
    for _ in range(5):
        s_cd = tr.observe(
            ["3177", "6333"],
            slot_items={0: "3177", 1: "6333"},
            occluded_slots=[2],
        )
        assert "3074" in s_cd["confirmed"]

    # 3) 玩家真正卖掉槽位 2（变空格，不再位于 occluded_slots）：连续 2 帧确认后才移除
    s_sell1 = tr.observe(["3177", "6333"], slot_items={0: "3177", 1: "6333"}, occluded_slots=[])
    assert "3074" in s_sell1["confirmed"]
    s_sell2 = tr.observe(["3177", "6333"], slot_items={0: "3177", 1: "6333"}, occluded_slots=[])
    assert "3074" not in s_sell2["confirmed"]
    assert s_sell2["confirmed"] == ["3177", "6333"]


def test_item_knowledge_file_generation_and_loading(tmp_path):
    """独立出装知识文件应能由 update_item_knowledge.py 稳定重建，并支持运行时读取与本地覆盖。"""
    import importlib.util

    from lolhex import item_rules

    spec = importlib.util.spec_from_file_location("update_item_knowledge", Path("scripts/update_item_knowledge.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    built = mod.build_knowledge()
    assert built["schema_version"] == 1
    assert built["patch"]
    assert "anti_heal" in built["counter_scenarios"]
    assert "anti_shield" in built["counter_scenarios"]
    assert any(x["item_id"] == "3123" and x["stage"] == "component" for x in built["counter_scenarios"]["anti_heal"]["items_by_role"]["ad"])
    assert any(x["item_id"] == "6609" for x in built["trap_items"])
    assert set(built["high_value_pool"]) == {"fighter", "assassin", "mage", "marksman", "tank", "support"}

    # 内置文件可直接加载，且支持本地热更新覆盖文件优先读取
    loaded = item_rules.load_item_knowledge()
    assert loaded.get("patch") == built["patch"]
    override = tmp_path / "item_knowledge.json"
    override.write_text(json.dumps({"patch": "99.99", "counter_scenarios": {}}, ensure_ascii=False), encoding="utf-8")
    assert item_rules.load_item_knowledge(override).get("patch") == "99.99"


def test_closed_shop_legendary_lock_and_open_shop_sell():
    """关店期间大件成装只进不出（死亡灰屏/复活淡入绝不误删），女神泪满层可自然进化，开店售出后才移除。"""
    from lolhex.vision.protocol import InventoryTracker

    locked = frozenset({"3074", "6333", "3004", "3042"})
    tr = InventoryTracker(confirm_frames=2, empty_confirm_frames=3)
    s0 = tr.observe(
        ["3074", "6333", "3123"],
        slot_items={0: "3074", 1: "6333", 2: "3123"},
        shop_open=True,
        locked_item_ids=locked,
    )
    assert set(s0["confirmed"]) == {"3074", "6333", "3123"}

    # 关店后连续 5 帧底部 HUD 彻底变黑/灰屏读空：大件成装 3074 & 6333 必须锁死不丢
    for _ in range(5):
        s_dead = tr.observe([], slot_items={}, occluded_slots=[], shop_open=False, locked_item_ids=locked)
        assert "3074" in s_dead["confirmed"]
        assert "6333" in s_dead["confirmed"]

    # 关店期间魔宗(3004)进化为魔切(3042)：允许旧 ID 替换为新 ID，不重复保留
    tr.observe(["3074", "6333", "3004"], slot_items={0: "3074", 1: "6333", 2: "3004"}, shop_open=True, locked_item_ids=locked)
    for _ in range(2):
        s_evo = tr.observe(["3074", "6333", "3042"], slot_items={0: "3074", 1: "6333", 2: "3042"}, shop_open=False, locked_item_ids=locked)
    assert "3042" in s_evo["confirmed"]
    assert "3004" not in s_evo["confirmed"]

    # 开店后卖掉 3074：连续 2 帧确认后正常移除
    tr.observe(["6333", "3042"], slot_items={1: "6333", 2: "3042"}, shop_open=True, locked_item_ids=locked)
    s_sold = tr.observe(["6333", "3042"], slot_items={1: "6333", 2: "3042"}, shop_open=True, locked_item_ids=locked)
    assert "3074" not in s_sold["confirmed"]
    assert set(s_sold["confirmed"]) == {"6333", "3042"}


def test_shop_left_bottom_inventory_fusion_prefers_clean_shop_sidebar():
    """开店时即使底部 HUD 被死亡灰化/冷却完全遮挡，商店左下侧 6 格干净装备栏也能 100% 还原已购成装。"""
    import base64

    from lolhex.data.icons import bundled_icons
    from lolhex.vision import shop as shop_mod

    raw_icons = bundled_icons().get("item") or {}
    pick_ids = ["3074", "6333", "3123", "2503", "4645", "3089"]
    decoded = {
        iid: cv2.imdecode(np.frombuffer(base64.b64decode(raw_icons[iid]), np.uint8), cv2.IMREAD_COLOR)
        for iid in pick_ids
        if iid in raw_icons
    }
    bank = shop_mod.ItemIconBank(decoded)
    canvas = np.full((1080, 1920, 3), 24, np.uint8)
    # 画商店深青蓝顶栏以通过外观门控
    ax0, ay0, ax1, ay1 = shop_mod.resolve_box(shop_mod.DEFAULT_LAYOUT.anchor_box, 1920, 1080)
    canvas[ay0:ay1, ax0:ax1] = (46, 26, 14)
    # 在静态网格放 4 件装备通过开店格子阈值
    for iid, box in zip(pick_ids[:4], shop_mod.DEFAULT_LAYOUT.grid_boxes):
        x0, y0, x1, y1 = shop_mod.resolve_box(box, 1920, 1080)
        canvas[y0:y1, x0:x1] = cv2.resize(decoded[iid], (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)
    # 仅在商店左下侧 6 格栏放已购装备（底部 HUD 保持纯黑模拟死亡灰化/遮挡）
    owned_ids = ["3074", "6333", "3123"]
    for iid, box in zip(owned_ids, shop_mod.DEFAULT_LAYOUT.shop_inventory_boxes):
        x0, y0, x1, y1 = shop_mod.resolve_box(box, 1920, 1080)
        canvas[y0:y1, x0:x1] = cv2.resize(decoded[iid], (x1 - x0, y1 - y0), interpolation=cv2.INTER_AREA)

    res = shop_mod.read_shop(canvas, bank)
    assert res["open"] is True
    assert res["inventory_meta"]["source"] == "shop_inventory"
    assert res["owned_items"] == owned_ids


def test_two_stage_enemy_strategy_knowledge_driven(tmp_path):
    """独立出装知识库应驱动阶段一双边开局分析、阶段二针对装/800g重伤小件/避开陷阱装及海克斯流派联动。"""
    from lolhex import item_rules
    from lolhex.config import Settings
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine

    eng = Engine(Settings(), home=tmp_path, store=PublicStore(tmp_path / "data", check_updates=False))
    # 阶段一：我方 4 法师 + 1 辅助，敌方双回复(索拉卡16/蒙多36)+双护盾(卡尔玛43/璐璐117)+奥恩516
    eng.state["allies"] = ["103", "99", "1", "63", "267"]
    prof = eng.set_enemies(["16", "36", "43", "117", "516"], source="loading_ocr")
    assert prof is not None
    assert prof["profile"]["heal_count"] >= 2
    assert prof["profile"]["shield_count"] >= 2
    assert "高回复/吸血" in prof["profile"]["tags"]
    assert "厚护盾" in prof["profile"]["tags"]
    opening = prof.get("opening_analysis")
    assert opening is not None
    assert opening["source"] == "rule"
    assert opening["disclaimer"] == item_rules.RULE_DISCLAIMER
    assert any("法穿" in note for note in opening["team_notes"])
    assert opening["key_threats"]

    # 阶段二：重伤提示应优先推荐 800g 小件（物理位 3123 死刑宣告），且绝不推荐低性价比陷阱装 6609/3165
    eng.set_hero("238")  # 劫（物理刺客）
    recs = eng.shop_recommendations("238")
    assert recs is not None
    rule_ids = {r["item_id"] for r in recs["rule_adjustments"]}
    assert "6609" not in rule_ids and "3165" not in rule_ids
    for r in recs["rule_adjustments"]:
        assert r["source"] == "rule"
        assert r["disclaimer"] == item_rules.RULE_DISCLAIMER
    assert any(t.get("item_id") == "3123" for t in recs["counter_tips"])

    # 海克斯流派联动：选到珠光护手(1048)时，阿狸推荐联动高爆发装并带规则声明
    eng.set_hero("103")
    eng.state["picked_augments"] = ["1048"]
    recs_ahri = eng.shop_recommendations("103")
    assert recs_ahri is not None
    assert recs_ahri["augment_synergies"]
    for syn in recs_ahri["augment_synergies"]:
        assert syn["source"] == "rule"
        assert syn["disclaimer"] == item_rules.RULE_DISCLAIMER
