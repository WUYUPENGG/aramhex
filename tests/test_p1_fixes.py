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
