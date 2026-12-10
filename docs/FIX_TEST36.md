# test.36 修复与加固记录（三选一折行防撑宽、选卡鼠标冻结防漂移、Tab 3×2 海克斯图标双重巩固与 2999 修复）

## 1. 元信息
- **日期**：2026-12-10
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本 / 目标标签**：基线 `test.35`（`2bcf465`）→ 目标 **`test.36`**（版本号 `1.3.0-test.36`）
- **实机证据路径**：`\\192.168.31.159\project\aramhex\test34问题\aramhex.log`、`20261210-222010-416-三选一.png`、`20261210-222435-467-三选一.png` 与 `\\192.168.31.159\project\aramhex\资料\计分板.png`

---

## 2. 逐项改动记录

### 2.1 三选一标注框严格对齐卡片宽度 + 向上自动折行（[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)）
- **问题现象**：`20261210-222010-416-三选一.png` 第 3 张卡（`将他们放倒倒倒`）因版本改动说明单行过长，把整个标注框横向撑出卡片左右边缘，而卡片上半图标区仍留有大块空白。
- **修复方案**：
  - 在 `BadgeLayer._badge_layout()` 中以卡片标题框宽 `base_w` 为宽度基准，版本说明超出单行像素宽时自动拆分为「`⚠ 26.24 削弱 · 数据延迟`」+ 最多 2 行 `↳` 折行数值明细，顺势向上展开利用卡片上半空白区；
  - 3 张卡保持完全一致的对齐宽度（如 1080p 基准 `310px`），零横向溢出，且 `paintEvent()` 延续原语义色渲染折行。

### 2.2 根治选卡误记（「精怪魔法」被误记为「歌利亚巨人」）（[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)）
- **实锤根因（`aramhex.log` L4192–L4209）**：
  - 玩家于 `22:18:34.76` 点击列 0「精怪魔法」后，识别器需等连续 3 帧读空（`1/3 → 2/3 → 3/3`，耗时 **1.13 秒**）才在 `22:18:35.885` 调 `_record_offer_pick()`；
  - 原逻辑在 `t + 1.13s` 再次调 `_sample_offer_cursor()` 读取当前鼠标位置，此时玩家鼠标已右移准备按 `P` 开商店并划过列 2「歌利亚巨人」，覆盖了真实选卡位置，导致错误记录 `1041 歌利亚巨人` 并连带错误推荐「心之钢」；
  - 此外原 `y_bot = max(b[3]) + avg_h * 7.8` 覆盖了卡片下方的重随 `C` 按钮。
- **修复方案**：
  - 收紧 `_infer_offer_cursor_col()` 的 `y_bot` 至 `max(b[3]) + avg_h * 4.8`，严格排除底部重随 `C` 按钮；
  - 三选一可见且 `misses == 0` 时，识别循环以 50ms 间隔被动采样鼠标所在卡片正文列；
  - **首次读空（`misses == 1`，点击后 <50ms）立刻调用 `_freeze_offer_cursor()` 冻结关闭前最后一刻鼠标列**；`_record_offer_pick()` 优先使用冻结列与可见期采样列，绝不再在 1.1s 后用漂移鼠标覆盖；
  - 同步归档每轮出现过的完整候选池（含重随卡）到 `state["offer_history"]`。

### 2.3 新增 Tab 记分板 3×2 海克斯图标「双重巩固校验」机制（[lolhex/vision/scoreboard.py](file:///Users/wuyupeng/project/aramhex/lolhex/vision/scoreboard.py)、[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)）
- **设计依据**：拳头官方本机 `127.0.0.1:2999` 与 LCU 均不暴露局内实时已选海克斯，而 Tab 记分板左右外翼固定展示每位英雄的 **3×2 = 6 格已选海克斯图标**（无叠层数字遮挡、空格与有图标方差相差 7 倍，实测 4K `计分板.png` 相似度达 `0.849–0.861`）。
- **实现细节**：
  - 在 `ScoreboardLayout` 补齐经 4K 实机精确校准的左右外翼 5×6 海克斯槽位坐标（`left_augments` / `right_augments`）；
  - 新增 `AugmentIconBank`（基于内置 246 枚 `augment_icons.json`，26×26 居中归一化灰度余弦匹配，对白银/黄金/棱彩染色不变）与 `read_my_augments()`：优先在 `offer_history` 本轮 3 选 1 候选池内精准消歧，无历史时兜底全库高阈值匹配；
  - `Engine.scan_scoreboard()` 在玩家按 Tab 时自动定位己方英雄所在行并调用 `reconcile_picked_augments()`：若实测图标与自动记录冲突（如误记的 `歌利亚巨人` vs 真实的 `精怪魔法`），自动替换校正 `picked_augments`、清空重复记录并即时刷新出装/海克斯联动缓存。

### 2.4 修复本机 `127.0.0.1:2999` 实时属性初始化参数 Bug（[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py#L2600)）
- **实锤根因（`aramhex.log` L35）**：`Engine._live_reader()` 误传 `LiveClientReader(timeout_s=0.6)`，与实际签名 `timeout: float = 0.6` 不符，导致每 2 秒抛出 `TypeError` 静默跳过，使 `750g 属性建议`、`暴击溢出预警` 与 `2999 已购装备同步` 未生效。
- **修复方案**：修正为 `LiveClientReader(timeout=0.6, fail_backoff_s=2.5)`。

---

## 3. 验收与不变量检查
- **新增专项单测**：[tests/test_test36_badge_wrap_and_augment_double_confirm.py](file:///Users/wuyupeng/project/aramhex/tests/test_test36_badge_wrap_and_augment_double_confirm.py)（已接入 [scripts/run_regression.py](file:///Users/wuyupeng/project/aramhex/scripts/run_regression.py) Gate 4），覆盖三选一折行宽度不变量、点击后漂移冻结防误记、重随按钮 Y 轴排除、Tab 3×2 图标自动将 `歌利亚巨人` 校正为 `精怪魔法` 并撤除错误心之钢联动、以及 `2999` 初始化修复。
- **5 道门禁全量回归**：`.venv/bin/python scripts/run_regression.py` 退出码 `0`：
  - Gate 1：`66 passed`（4.1s）
  - Gate 2：`78 passed`（12.1s）
  - Gate 3：`4 passed`（1.3s）
  - Gate 4：`149 passed`（8.4s）
  - Gate 5：**`1399 passed, 18 skipped`**（0 失败）
- **合规红线**：全部基于截屏图像匹配与只读鼠标坐标读取，无全局按键钩子、无 LCU 写操作、无进程内存读取，已通过 Gate 3 只读静态审计。
