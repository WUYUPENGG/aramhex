# `test.30` 修复与回归体系建设记录（命运武器自动捕获联动 + 小地图双边像素对齐 + 5 道门禁回归流程）

- **日期**：2026-12-08
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`test.29`（提交 `d37406f`）→ **目标标签**：`test.30`（`1.3.0-test.30`）
- **用户实机反馈与需求**：
  1. 对局浮窗宽度感觉还是没有对齐右下角小地图；
  2. 第一件选了「命运之武器（`3081`）」之后商店并没有出装推荐联动；
  3. 建立一套完整的标准化回归测试流程（覆盖逻辑、画面识别、延迟性能预算与既有契约），每次更新后强制执行。

---

## 一、本轮修复与新增详情

### 1. 彻底修复「命运之武器（`3081`）」等已选海克斯未联动问题
- **实锤根因**：
  1. `lolhex/engine.py` 虽定义了 `set_picked_augments()`/`add_picked_augment()`，但局内三选一关闭时从未自动写入 `picked_augments`，导致局内 `picked_augments` 始终为 `[]`；
  2. `lolhex/engine.py:1840-1853` 接入 `hero_augment_items.json` 时使用 `insert(0, ...)` 将 Top-3 装备倒序排列，且 `priority_override=False`，导致未将命运武器首件最高胜率传说装备提权为 `next_recommended_id`。
- **具体改动**：
  - `lolhex/engine.py`：
    - `_on_offer()` 期间持续采样鼠标所在三选一卡片列（`_infer_offer_cursor_col` / `_sample_offer_cursor`），三选一关闭时（`_record_offer_pick`）自动将玩家点击的海克斯写入 `picked_augments`，并保留 `last_offer_slots` 供快捷校正，同时同步重算 2999 实时属性建议（如拿到 `1336 升级：无尽之刃` 立刻解除暴击溢出提醒）；
    - 新增 `toggle_picked_augment()`；
    - 修正 `hero_augment_items.json` 为正序读取，且拿到 `3081 命运之武器` 且尚未完成首件传说成装（`owned_complete == 0`）时，自动将 Top-1 最高胜率联动首件的 `priority_override` 设为 `True` 并带 `badge_label="命运武器"`，首件出完后自动解除提权回归常规核心路线。
  - `lolhex/ui/overlay.py`：在 `ControlPanel` 信息卡内新增默认隐藏的 1 行紧凑「已选海克斯 / 最近三选一快捷确认条」（`aug_pick_bar`），显示 `✓命运之武器` 并支持 1 键补录/取消。

### 2. 彻底修复浮窗与右下角小地图左右双边像素对齐
- **实锤根因**：
  1. `lolhex/ui/overlay.py` `_sync_resolution_scale()` 曾读取 `self.body_win.devicePixelRatioF()`（窗口首次显示前在 Windows 上可能返回 `1.0`），而 `_place_body()` 用 `self.devicePixelRatioF()`（如 `1.5`）换算物理宽度，造成 4K 下被二次放大到 `780px`，且 `body_win` 未同步 `setFixedWidth()`；
  2. `_place_body()` 曾按浮球位置（离屏右 `12 × scale` = 18–24px）对齐 `body_win` 右边，而真实小地图右边框仅距屏幕最右 2–5px，导致整体偏左 20px。
- **具体改动**：
  - `lolhex/ui/overlay.py`：`_sync_resolution_scale()` 与 `_place_body()` 统一使用 `self.devicePixelRatioF()`，同时锁住 `body` 与 `body_win` 宽度，并在 `_sync_resolution_scale` 记录精确物理宽 `_target_phys_w`；
  - 对局内未手拖位置时（`not in_client and align_right and not has_custom`），`_place_body()` 将详情卡片右边缘直接对齐 `rect.right - max(2, round(h * 0.002))`、物理宽对齐 `_target_phys_w`，使浮窗左右两条垂直边与右下角小地图左右外框像素级垂直对齐（浮球图标本身保持 `12 × scale`，守住既有浮球热区测试契约）。

### 3. 建立 5 道门禁标准化回归测试流程（写入 `AGENTS.md` 硬规则）
- **新增脚本**：`scripts/run_regression.py`（支持 `--fast` 23s 快速自检 Gate 1–4，以及默认完整 Gate 1–5 含全量套件）；
- **新增性能与闭环门禁测试**：`tests/test_regression_perf_and_vision.py`（覆盖命运武器自动采集与首件提权闭环、4K 150% DPI 小地图双边像素对齐、6 项热路径延迟硬门槛、以及 `lolhex/` 生产代码只读红线与敏感信息静态审计）；
- **新增流程手册**：`docs/REGRESSION_TEST_FLOW.md`，并在 `AGENTS.md` 登记为每次代码更新/发包前的强制检查步骤。

---

## 二、验收与不变量检查

- **5 道门禁执行结果**：
  - Gate 1（核心推荐/出装单一真源/海克斯联动/只读合规）：`61 passed`（3.2s）
  - Gate 2（P0/P1 画面识别协议/防闪烁防残影/独立看门狗）：`78 passed`（11.1s）
  - Gate 3（命运武器闭环/4K 小地图双边对齐/延迟预算/静态合规审计）：`4 passed`（1.9s）
  - Gate 4（UI 主题隔离/浮窗焦点/首轮热区/按需浮球/缩放不变量）：`117 passed`（7.2s）
  - Gate 5（全量 pytest 套件）：`1362 passed, 18 skipped`（0 失败）
