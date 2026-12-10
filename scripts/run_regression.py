#!/usr/bin/env python3
"""AramHex（海斗帮手）标准化 5 道门禁回归测试执行器。

用法：
  .venv/bin/python scripts/run_regression.py          # 完整 5 道门禁（发包前必跑，含全量 pytest）
  .venv/bin/python scripts/run_regression.py --fast   # 快速 4 道门禁（约 15 秒，开发自测随时跑）
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

GATES: list[tuple[str, str, list[str], bool]] = [
    (
        "Gate 1",
        "核心推荐逻辑、出装单一真源、海克斯联动与只读合规",
        [
            "tests/test_recommend.py",
            "tests/test_server_builds.py",
            "tests/test_lcu_readonly.py",
            "tests/test_test15_fixes.py",
            "tests/test_test20_fixes.py",
            "tests/test_phase2_live_and_pool.py",
            "tests/test_test27_shop_and_reroll.py",
            "tests/test_test32_counter_comp_and_ui.py",
        ],
        False,
    ),
    (
        "Gate 2",
        "画面识别协议（P0/P1）、防闪烁防残影与商店看门狗",
        [
            "tests/test_p0_build_audit.py",
            "tests/test_p0_recognition_protocol.py",
            "tests/test_p1_fixes.py",
            "tests/test_offer_publish_continuity.py",
            "tests/test_sequential_reroll.py",
            "tests/test_batch2_vision.py",
            "tests/test_test28_minimap_watchdog_lowpower.py",
        ],
        False,
    ),
    (
        "Gate 3",
        "命运武器闭环、小地图对齐、延迟性能预算与静态合规审计",
        [
            "tests/test_regression_perf_and_vision.py",
        ],
        False,
    ),
    (
        "Gate 4",
        "UI 主题隔离契约、浮窗焦点与缩放几何不变量",
        [
            "tests/test_theme.py",
            "tests/test_overlay_focus.py",
            "tests/test_overlay_fit.py",
            "tests/test_overlay_scale.py",
            "tests/test_overlay_first_offer.py",
            "tests/test_overlay_on_demand.py",
            "tests/test_review_113_regressions.py",
            "tests/test_test33_frame_styles.py",
            "tests/test_test34_patch_notes_and_onboarding.py",
            "tests/test_test36_badge_wrap_and_augment_double_confirm.py",
        ],
        False,
    ),
    (
        "Gate 5",
        "全量 pytest 回归套件（0 失败硬门槛）",
        [],
        True,
    ),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="执行 AramHex 标准化 5 道门禁回归测试")
    parser.add_argument("--fast", action="store_true", help="仅跑 Gate 1–4 关键门禁（跳过 Gate 5 全量套件）")
    args = parser.parse_args()

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    results: list[tuple[str, str, bool, float]] = []
    overall_ok = True
    t_total0 = time.perf_counter()

    print("=" * 72)
    print(f"AramHex 标准化回归测试流程（{'快速模式 Gate 1-4' if args.fast else '完整模式 Gate 1-5'}）")
    print("=" * 72)

    for gate_id, title, targets, full_only in GATES:
        if args.fast and full_only:
            continue
        cmd = [sys.executable, "-m", "pytest", "-q", *targets]
        print(f"\n▶ [{gate_id}] {title}")
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, cwd=ROOT, env=env)
        dt = time.perf_counter() - t0
        ok = proc.returncode == 0
        results.append((gate_id, title, ok, dt))
        status = "PASS ✅" if ok else "FAIL ❌"
        print(f"◀ [{gate_id}] {status}（耗时 {dt:.1f}s）")
        if not ok:
            overall_ok = False
            break

    total_dt = time.perf_counter() - t_total0
    print("\n" + "=" * 72)
    print("回归测试汇总")
    print("=" * 72)
    for gate_id, title, ok, dt in results:
        print(f"  {'✅' if ok else '❌'} {gate_id:<6} | {dt:6.1f}s | {title}")
    print("-" * 72)
    print(f"总耗时：{total_dt:.1f}s | 最终结论：{'全部通过 ✅ 可以发包' if overall_ok else '存在失败 ❌ 禁止发包'}")
    print("=" * 72)
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
