# `test.20` 修复与升级交接记录（已完成并验证）

> 完成日期：2026-12-06  
> 所在分支：`feat/apple-ui-contract-preview`  
> 目标测试标签：**`test.20`**（对应 `docs/PLAN_TEST19_FIXES.md` 全部 6 项立即修复任务 + 公共层数据收口）  
> 实机证据截图：Samba `/Volumes/project/aramhex/错误统计/友方是识别错误.png`  
> 全量回归验证：`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q` → **`1341 passed, 18 skipped`**（18 = Windows-only，零失败）

---

## 一、本轮已完成修复清单（6 / 6 全部落地 ✅）

### 1. ✅ 修复 Tab 记分板与加载页敌我判反（解决我方剑圣误判为敌方）
- **根因**：`lolhex/vision/scoreboard.py` 原硬编码左列=我方、右列=敌方；实机 4K 截图 `友方是识别错误.png` 中玩家（巨魔）与队友（剑圣等）在记分板**右侧（蓝底/蓝字比分）**，敌方在**左侧（红底/红字比分）**。`lolhex/vision/loading.py` 在金色玩家名未命中时也会默认上排=我方。
- **改动**：
  - `lolhex/vision/scoreboard.py`：新增 `detect_scoreboard_ally_side()`，按「己方 `my_hero_id` 独占列 > 选人已知 `known_ally_ids` 重合度 > 顶栏左右比分红蓝颜色（实机验证红 `1042` vs 蓝 `1116`）」三重信号自动判别 `ally_side` 并互换左右列；`ScoreboardTracker` 在归属纠正时自动互换历史桶防污染。已在实机 4K 图验证输出 `ally_side: right`、`allies: ['Ezreal', 'MasterYi', 'Trundle']`、`enemies: ['Brand', 'MonkeyKing']`。
  - `lolhex/vision/loading.py`：`read_loading_screen()` 增加 `known_ally_ids` 投票校验。
  - `lolhex/engine.py`：`scan_scoreboard()` 与 `scan_loading_enemies()` 传入 `my_hero_id` 与 `_known_ally_ids()`。

### 2. ✅ 海克斯 × 装备联动优先推荐（如「钢化你心」→ 优先心之钢）
- **改动**：
  - `lolhex/item_rules.py`：新增 `DIRECT_AUGMENT_ITEMS`（含 `1152 钢化你心 → 3084 心之钢`）并在 `recommend_augment_synergy_items()` 支持 `skipped_items` 与 `priority_override=True`，哪怕目标英雄常规选取率偏低也会强制提权。
  - `lolhex/engine.py`：新增 `set_picked_augments()` / `add_picked_augment()`；改造 `shop_recommendations()`，命中 `priority_override` 联动海克斯时直接改写 `next_recommended_id`（并同步驱动商店绿框与分类指引），且对第 3 件起（`owned_complete >= 2`）启用阶段门控敌方针对防装提权（前 1–2 件保护核心装）。
  - `lolhex/ui/overlay.py`：局内出装卡片展示 `海克斯联动（规则·非统计）` 提示行。

### 3. ✅ 校准敌方针对防装池 + 等价表与 Wilson 工具函数下沉
- **改动**：
  - `lolhex/data/item_knowledge.json`：
    - `anti_ad_burst_cc.items_by_role.tank` 改为 **`3143 兰顿之兆` → `3075 荆棘之甲` → `3110 冰霜之心`**（移除 `2502 无终恨意` 的纯抗 AD 首推位）；
    - `anti_ap_burst_poke.items_by_role.tank` 改为 **`2504 败魔` → `3065 振奋铠甲（绿甲）` → `4401 自然之力`**。
  - `lolhex/data/public.py`：统一收口 `EQUIV_ITEMS`、`expand_owned_items()`（替代 `engine.py` 内联表）与 `wilson_lower_bound()`。

### 4. ✅ 游戏内悬浮窗全面精简 + 去掉大灰框 + 透明度可调
- **改动**：
  - `lolhex/ui/overlay.py`：
    - **队友栏（`mate_bar`）**：选人阶段与赛后大厅保留（方便标记避坑），**进入局内（`phase == "ingame"`）自动隐藏**（同时修复未展开时切换阶段未隐藏的边界）；
    - **阵容栏（`enemy_bar`）**：删除冗长的 `双边分析（规则·非统计）：优先保xx...` 行，仅留简洁敌我英雄 + 关键标签 + 发育优势；
    - **出装栏（`info_card`）**：局内隐藏**召唤师技能**（`buildview.lines(..., show_summoners=not in_game)`，选人阶段保留）与**推荐海克斯**行；
    - **去大灰框 + 透明度可调**：移除 `QWidget#body` 外边框（`border: none`，保留 `PANEL_BG["standard"] == "#101318ee"` 守住测试不变量）；底部新增 **`透明 XX%` 滑块（`25%–100%`）**，实时调节内部卡片透明度并持久化到 `settings.overlay_opacity`。
  - `lolhex/ui/buildview.py`：`lines()` 新增 `show_summoners: bool = True` 参数。

### 5. ✅ 修复局内悬浮窗 / 布隆浮球无法拖动
- **改动**：
  - `lolhex/config.py`：新增 `overlay_custom_pos: list` 持久化配置（存相对游戏窗口的归一化 `[rx, ry]`）。
  - `lolhex/ui/overlay.py`：给 `self.btn` 安装拖拽事件过滤器：短按（位移 `< 5px`）= 展开/收起；按住拖动（位移 `≥ 5px`）= 自由移动浮球、详情面板实时跟随（左半屏左对齐、右半屏右对齐防出屏），松手持久化自定义位置且不误触收起；`place()` 优先使用自定义位置不再被 250ms 定时器弹回，底部新增 `复位位置` 链接一键恢复默认角落。

### 6. ✅ 悬浮窗内新增「跳过」装备功能（+ 预留脱敏学习事件）
- **改动**：
  - `lolhex/engine.py`：新增 `state["skipped_items"]`、`state["build_feedback_events"]` 及 `skip_recommended_item()` / `reset_skipped_items()`；跳过后 `shop_recommendations()` 自动顺延下一件并同步刷新商店框选与合成件，新开局/切换英雄自动清空。
  - `lolhex/ui/overlay.py`：在局内当前推荐装/合成件行旁增加 **`[跳过]`** 与 **`[恢复(N)]`** 交互链接。

---

## 二、遗留与后续规划（不阻塞 `test.20` 发包）

1. **玩家出装学习与自建服务器 opt-in 上报**（原第 7 项）：`Engine.state["build_feedback_events"]` 已按脱敏结构预留跳过事件，后续只需在设置页增加 opt-in 开关 + 服务器 Endpoint，并对局结束时汇总实购序列异步上报。
2. **Tab 记分板我方海克斯图标自动识别深化**：因多个海克斯共用底图且 22px 图标存在边距差异，后续可结合三选一 OCR 历史候选集做约束匹配，进一步提升全自动写入 `picked_augments` 的准确率。

---

## 三、验收与不变量检查

- **全量回归**：`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q` → **`1341 passed, 18 skipped`**（0 failed）。
- **新增专项单测**：`tests/test_test20_fixes.py`（6 项全绿），并同步更新 `tests/test_batch2_vision.py:937` 以匹配移除冗长双边分析文案的新契约。
- **工程不变量**：
  - `test_mainwindow_cloud.py`（`PANEL_BG["standard"] == "#101318ee"`、云控背景开关）全绿；
  - `test_theme.py`（`test_overlay_is_pixel_identical`）全绿；
  - `test_equipment_bands.py` 全绿；
  - 客户端接触红线 100% 守住（零写操作、零 SGP/内存/模拟输入）。
