# test.34 功能交付记录（海克斯大乱斗版本公告改动提醒 & 首次安装 6 步使用教程）

## 1. 元信息
- **日期**：2026-12-09
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本 / 目标标签**：基线 `test.33`（`5972a52`）→ 目标 **`test.34`**（版本号 `1.3.0-test.34`）
- **需求范围（已与用户确认）**：
  1. 根据国服官方版本更新公告，**仅提取「海克斯大乱斗」专属的英雄平衡修正与强化符文改动**（过滤召唤师峡谷全局技能与《云顶之弈》公告），并对数据同步延迟做出提醒；
  2. 英雄改动放进局内悬浮窗（及主界面出装页），海克斯改动直接加在三选一选择框与符文介绍榜；
  3. 增加首次安装后的交互式 6 步新手使用教程，联动主窗口切页并依次说明每块功能怎么点、怎么用。

---

## 2. 逐项改动记录

### 2.1 海克斯大乱斗专属版本公告抓取、解析与数据滞后判定
- **新增 [lolhex/data/patch_notes.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes.py)**：
  - 免鉴权只读直连腾讯国服官方 `lol.qq.com` 公告接口（`target=23` 版本公告 + `target=24` 不停机热修），严格剔除《云顶之弈》公告（包括标题不含「云顶」但首段标明云顶的热修）。
  - 纯函数解析器 `parse_aram_hex_patch_notes()` 仅提取「海克斯大乱斗」章节下的 `英雄` 平衡修正与 `强化符文` 改动，自动按指标方向判定 `buff`（增强）/ `nerf`（削弱）/ `adjust`（调整）/ `new`（新增）——其中 `承受伤害 / 冷却时间 / 法力消耗` 遵循“数值变小即增强”。
  - `compute_stats_lag()` 对比公告版本/发布时间与统计数据集采样窗（兼容国服 `26.23` ↔ 构建号 `16.23`），在统计数据落后或跨版本混采时标明 `stats_lag=True`。
  - `PatchNotesStore` 支持秒载离线快照与本地缓存，后台 6 小时静默原子刷新，查询 O(1) 零 I/O。
- **新增内置离线快照与抓取脚本**：
  - [lolhex/data/patch_notes_bundled.json](file:///Users/wuyupeng/project/aramhex/lolhex/data/patch_notes_bundled.json)（已实测抓取国服 `26.23版本更新公告`：10 位海斗英雄修正 + 7 条强化符文改动）与 [scripts/fetch_patch_notes.py](file:///Users/wuyupeng/project/aramhex/scripts/fetch_patch_notes.py)。
  - [packaging/lolhex.spec](file:///Users/wuyupeng/project/aramhex/packaging/lolhex.spec) 同步打包 `patch_notes_bundled.json`，确保便携版离线开箱即用。

### 2.2 数据链路与三大展示触点
- **数据层与推荐透传**：
  - [lolhex/data/store.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/store.py)：挂载 `PatchNotesStore`，提供 `hero_patch_note()`、`augment_patch_note()`、`patch_notes_meta()` 与 `refresh_patch_notes()`。
  - [lolhex/recommend.py](file:///Users/wuyupeng/project/aramhex/lolhex/recommend.py) / [lolhex/panel.py](file:///Users/wuyupeng/project/aramhex/lolhex/panel.py) / [lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)：在不改变原有胜率打分与排序算法的前提下，透传 `patch_change`、`hero_patch_note`、`patch_notes_meta`。
- **触点 1 · 局内海克斯三选一框 & 主界面海克斯选择页**：
  - [lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)（`BadgeLayer`）与 [lolhex/ui/mainwindow.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/mainwindow.py)（`_render_offer`）：受版本改动的海克斯直接叠加醒目彩色提示行（珊瑚红 `⚠ 削弱` / 翠绿 `▲ 增强` / 棱彩紫 `✦ 新增` / 琥珀 `◆ 调整`，滞后时自动带 `数据延迟`）。
- **触点 2 · 符文介绍与推荐海克斯榜单**：
  - [lolhex/ui/cards.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/cards.py)（`AugmentsBoard`）：顶部展示版本同步/数据延迟提示条，每张受改动海克斯卡附加彩色改动角标芯片、单行变动摘要，并在 Tooltip 中展示完整公告条款；尚无足够胜率样本的新增海克斯也会保留显示。
- **触点 3 · 局内悬浮窗 & 主界面英雄出装页**：
  - [lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)（`ControlPanel`）：仅当当前英雄有海斗专属修正时，在出装信息顶部显示 1 行彩色 `海斗修正` 提醒（无改动零占地）。
  - [lolhex/ui/cards.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/cards.py)（`BuildsBoard`）：选定受改动英雄时在顶部显示「海斗专属版本平衡改动」信息卡。

### 2.3 首次安装 6 步交互式使用教程
- **新增 [lolhex/ui/onboarding.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/onboarding.py)**（`OnboardingTourDialog`）：
  - 6 步向导依次覆盖：① 窗口/无边框模式准备 → ② 出装与加点页（联动切 Tab 0 + 高亮侧栏与搜索框）→ ③ 英雄排行页（联动切 Tab 3）→ ④ 海克斯选择页（联动切 Tab 1）→ ⑤ 对局内浮窗与商店框选 → ⑥ 个性化设置页（联动切 Tab 2）。
  - 支持上一步 / 下一步 / 跳过引导，自动适应深/浅主题并在关闭/完成时彻底清理临时高亮属性并持久化 `seen_welcome = True`。
- **接入 [lolhex/ui/mainwindow.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/mainwindow.py)、[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)、[lolhex/ui/theme.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/theme.py)**：
  - 首次安装自动以 6 步向导替代原单句无边框弹窗（若正在对局中则自动推迟至回到游戏外弹出，不抢焦点）；
  - 主界面顶部工具条「帮助」旁新增 **「使用教程」** 按钮，随时可重看。

---

## 3. 遗留与后续规划
- 未来国服发布 `26.24` 等新版本公告时，客户端后台每 6 小时会自动抓取并覆盖本地缓存，无需发新版程序即可实时提醒新版本削弱/增强与数据同步延迟。

---

## 4. 验收与不变量检查
- **新增专项回归单测**：[tests/test_test34_patch_notes_and_onboarding.py](file:///Users/wuyupeng/project/aramhex/tests/test_test34_patch_notes_and_onboarding.py)（已接入 [scripts/run_regression.py](file:///Users/wuyupeng/project/aramhex/scripts/run_regression.py) Gate 4），验证 TFT 过滤、仅海斗专属提取、方向判定、数据滞后判定、三选一/浮窗提醒与 6 步教程切页/高亮清理/持久化。
- **5 道门禁全量回归**：`.venv/bin/python scripts/run_regression.py` 退出码 `0`：
  - Gate 1：`66 passed`（4.1s）
  - Gate 2：`78 passed`（12.1s）
  - Gate 3：`4 passed`（1.3s）
  - Gate 4：`144 passed`（7.5s）
  - Gate 5：**`1394 passed, 18 skipped`**（0 失败）
- **合规与 UI 契约**：所有网络请求均为公开只读公告 GET，无任何客户端写操作或敏感信息；已通过 Gate 3 只读静态审计与 Gate 4 UI 主题隔离/几何契约。
