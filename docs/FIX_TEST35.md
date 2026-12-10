# test.35 修复与交付记录（26.24 公告解析校准 + 正式纳入「好哥们布隆」新名与布隆魄罗新图标）

## 1. 元信息
- **日期**：2026-12-10
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本 / 目标标签**：基线 `test.34`（`08da56d`）→ 目标 **`test.35`**（版本号 `1.3.0-test.35`）
- **问题来源**：
  1. 2026-12-10 线上实测刚发布的国服 **`26.24版本更新公告`**，发现 4 处解析/展示细节瑕疵；
  2. 用户反馈 `test.34` 图标未更新——排查确认新布隆+魄罗图标（`icon.png` / `lolhex.ico`）与改名 **「好哥们布隆」** 的 11 个文件于 12-10 15:25 修改在工作区但尚未提交打标，本版一并提交打包。

---

## 2. 逐项改动记录

### 2.1 修复 `26.24` 实测暴露的 4 处海克斯公告解析与展示问题
- **冒号名强化符文独立拆分（[lolhex/data/patch_notes.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes.py)）**：
  - 支持本身含中文冒号的强化符文名（如 `升级：焚天`、`升级：耀光`、`任务：钢化你心`）通过精确规范化匹配独立成条，同时继续排除 `新增 效果：...` 等说明行；修复 `26.24` 的 `升级：焚天(2143)` 被吞进 `黄铜爆音` 的问题（9 条符文全量拆出）。
- **叠层门槛类指标与导语方向校准（[lolhex/data/patch_notes.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes.py)）**：
  - `_LOWER_IS_BETTER_KWS` 新增 `每级 / 所需 / 需要 / 要求 / 阈值`，并新增 `_extract_intro_hints()` 按单句边界提取「海克斯大乱斗」导语中的官方定性方向，修复 `泰坦的坚决(1001)`（`每级【战神附体】层数 7⇒8`）被误判为增强的问题（现准确判为 `26.24 削弱`）。
- **摘要精简与去残缺括号（[lolhex/data/patch_notes.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes.py)）**：
  - `_compact_line()` 清理 `+` 与 `(` 截断残留，修复 `黄铜爆音(3071)` 残缺左括号（现干净输出 `伤害 120-140⇒90-160`）；`_summarize_lines()` 在多条款时优先选精炼数值条款（`终极九头蛇` 优先展示 `被动伤害 80%攻击力⇒60%攻击力`）。
- **局内三选一框行宽收紧（[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)）**：
  - `BadgeLayer._badge_layout()` 将单行改动摘要限制在 18 字以内，避免长文本撑宽游戏内三选一标注框；完整数值明细保留在主界面三选一卡片与符文榜 Tooltip。
- **内置离线快照更新至 `26.24`（[lolhex/data/patch_notes_bundled.json](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes_bundled.json)）**：
  - 已由 `scripts/fetch_patch_notes.py` 刷新至国服 `26.24版本更新公告`（9 条强化符文全覆盖，自动触发 `stats_lag=True` 提示统计数据仍在 `16.23`）。

### 2.2 正式纳入「好哥们布隆」改名与布隆+魄罗新图标
- 纳入工作区已定稿的新版布隆竖大拇指 + 左肩吐舌魄罗图标（[lolhex/ui/icon.png](file:///Users/wuyupeng/project/aramhex/lolhex/ui/icon.png) 256×256 RGBA 与 [packaging/lolhex.ico](file:///Users/wuyupeng/project/aramhex/packaging/lolhex.ico) 16/24/32/48/64/128/256 全套 7 档尺寸）；
- 纳入「好哥们布隆」显示名切换（`__main__.py`、`mainwindow.py`、`overlay.py`、`onboarding.py`、`workers.py`、`packaging/LolHex.iss`、`packaging/launcher.py`、`packaging/version_resource.py`），并顺手补齐 [lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py#L731) 残留的 1 处旧名提示。

---

## 3. 验收与不变量检查
- **新增/更新专项单测**：[tests/test_test34_patch_notes_and_onboarding.py](file:///Users/wuyupeng/project/aramhex/tests/test_test34_patch_notes_and_onboarding.py) 新增 `test_parse_2624_colon_augment_and_direction_and_clean_summary`，锁死冒号符文拆条、`泰坦的坚决` 削弱判定、无残缺括号、精炼数值优先及 `BadgeLayer` 单行长度 ≤36 字符不变量。
- **5 道门禁全量回归**：`.venv/bin/python scripts/run_regression.py` 退出码 `0`：
  - Gate 1：`66 passed`（4.9s）
  - Gate 2：`78 passed`（11.8s）
  - Gate 3：`4 passed`（1.4s）
  - Gate 4：`145 passed`（7.7s）
  - Gate 5：**`1395 passed, 18 skipped`**（0 失败）
- **合规与打包**：已确认 `packaging/lolhex.spec` 使用 `icon="lolhex.ico"` 且同步打包 `patch_notes_bundled.json`，Windows 便携包将自带最新图标与 `26.24` 离线快照。
