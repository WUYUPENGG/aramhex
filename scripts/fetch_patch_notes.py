"""离线抓取国服官方最新「海克斯大乱斗」版本公告并生成内置快照 lolhex/data/patch_notes_bundled.json。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lolhex.data import patch_notes, store


def main() -> int:
    static = store.bundled_static()
    heroes = static.get("heroes") or {}
    augments = static.get("augments") or {}
    doc = patch_notes.fetch_latest_aram_patch_notes(heroes, augments, timeout=12.0)
    if not doc:
        print("未能从国服官方公告接口抓取到海克斯大乱斗版本公告。", file=sys.stderr)
        return 1
    # 内置快照 fetched_at 记 0，确保客户端启动后仍会按周期检查更新
    doc["fetched_at"] = 0
    out = patch_notes.BUNDLED_PATH
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"已写入 {out.name}: patch={doc['patch']} ({doc['title']}, {doc['published_at']}) | "
        f"英雄修正={len(doc['heroes'])} 条, 强化符文改动={len(doc['augments'])} 条"
    )
    for hid, h in list(doc["heroes"].items())[:6]:
        print(f"  [英雄] {h['name']}({hid}) [{h['badge']}] {h['short']}")
    for aid, a in list(doc["augments"].items()):
        print(f"  [符文] {a['name']}({aid}) [{a['badge']}] {a['short']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
