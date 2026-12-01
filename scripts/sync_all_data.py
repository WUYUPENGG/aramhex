"""一键定时同步全部上游数据与出装知识库（适合 cron / Jenkins / 人工定期执行）。

    python scripts/sync_all_data.py                # 完整同步：统计包 + 腾讯官方资料 + 出装知识库 + 校验
    python scripts/sync_all_data.py --skip-static  # 跳过耗时的腾讯单英雄抓取，仅同步统计包 + 重建知识库

同步顺序：
1. scripts/update_data.py            拉取上游 czgreat/aramhex-data 最新统计包 → lolhex/data/bundled/
2. scripts/update_static.py          拉取腾讯官方英雄/海克斯/出装/图标 → lolhex/data/{static,hero}_bundled.json & item_icons.json
3. scripts/update_item_knowledge.py  基于最新统计与规则重建独立出装知识文件 → lolhex/data/item_knowledge.json
4. scripts/check_release_data.py     校验全部内置数据完整性
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(script: str, extra: list[str] | None = None) -> None:
    cmd = [sys.executable, str(ROOT / "scripts" / script), *(extra or ())]
    print(f"==> 运行：{' '.join(cmd)}", flush=True)
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        raise SystemExit(f"{script} 失败（退出码 {res.returncode}）")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="定时同步统计数据、腾讯官方资料与出装知识库")
    ap.add_argument("--skip-data", action="store_true", help="跳过上游统计包同步")
    ap.add_argument("--skip-static", action="store_true", help="跳过腾讯官方资料同步")
    ap.add_argument("--from", dest="data_src", type=Path, help="传给 update_data.py 的本地统计仓库路径")
    args = ap.parse_args(argv)

    if not args.skip_data:
        extra = ["--from", str(args.data_src)] if args.data_src else []
        _run("update_data.py", extra)
    if not args.skip_static:
        _run("update_static.py")
        mixed_out = ROOT / "lolhex" / "data" / "hero_bundled.mixed.json"
        mixed_out.unlink(missing_ok=True)
        try:
            _run(
                "mix_recommendations.py",
                [
                    "--static",
                    str(ROOT / "lolhex" / "data" / "static_bundled.json"),
                    "--heroes",
                    str(ROOT / "lolhex" / "data" / "hero_bundled.json"),
                    "--output",
                    str(mixed_out),
                ],
            )
            mixed_out.replace(ROOT / "lolhex" / "data" / "hero_bundled.json")
        finally:
            mixed_out.unlink(missing_ok=True)
    _run("update_item_knowledge.py")
    _run("check_release_data.py")
    print("全部数据与出装知识库同步并校验完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
