# `test.19` 实机反馈问题与升级修改清单（供新会话 / 后续 Agent 继承）

> 记录日期：2026-12-06  
> 基线分支：`feat/apple-ui-contract-preview`（基于 `test.19` 实机测试反馈整理）  
> **发包标签提醒**：仓库中 `test.19` 标签已存在（见 `AGENTS.md` 第 7 条，禁止复用测试号）；本清单全部改完打测试包时，请递增使用 **`test.20`**。  
> 实机证据截图：Samba `/Volumes/project/aramhex/错误统计/友方是识别错误.png`（4K 实机 Tab 记分板）

---

## 一、本次必须落地的 6 项修改

### 1. 修复 Tab 记分板 & 加载页敌我阵容判反（如我方剑圣被识别为敌方剑圣）

- **实机证据与根因**：
  - 实机 4K 截图 `友方是识别错误.png` 证实：本局玩家为**巨魔之王（11/11/18）**，位于 Tab 记分板**右侧（蓝底）**，同侧队友包含 **EZ、锤石、死歌、无极剑圣（24/13/17）**；敌方火男、发条、人马、猴子位于**左侧（红底）**。
  - `lolhex/vision/scoreboard.py:201-214` 的 `read_scoreboard()` 硬编码了「左列=我方、右列=敌方」，当红蓝方位置与默认相反时，我方全队（含剑圣）会被当成敌方。
  - `lolhex/vision/loading.py:139-156` 的 `read_loading_screen()` 在金色己方玩家名未命中且 `my_hero_id` 未匹配时，静默默认「上排=我方、下排=敌方」，红方对局同样可能整队判反。
- **修改方案**：
  1. `lolhex/vision/scoreboard.py`：
     - `read_scoreboard()` 增加可选参数 `my_hero_id: str | None = None`、`known_ally_ids: set[str] | None = None`。
     - 扫描左右两列后，按三重信号自动判别哪列是我方：
       1. 已知 `my_hero_id` / `known_ally_ids` 命中左列 vs 右列的数量对比；
       2. 左右两列行背景的色偏（蓝青底 vs 暗红底）；
       3. 若判定右侧为我方，自动互换 `allies` 与 `enemies`（同时对应 `ally_ids` / `enemy_ids`）。
     - `lolhex/engine.py:scan_scoreboard()` 调用 `read_scoreboard()` 时传入当前 `self.state.get("hero_id")` 与选人/加载阶段已知的我方英雄集合。
  2. `lolhex/vision/loading.py`：
     - `read_loading_screen()` 传入选人阶段已知 `known_ally_ids` 参与 `self_side` 投票校验；若 `self_side` 仍无法确定，避免盲目覆盖已确认阵容。
  3. 敌我集合互斥校验：非镜像冲突时按高置信度归属去重，避免己方英雄误入 `enemies`。

---

### 2. 海克斯 × 装备联动优先改推荐出装（如「钢化你的心」→ 优先心之钢）

- **现状根因**：
  - `lolhex/engine.py:184` 的 `state["picked_augments"]` 目前是预留空列表，尚未接通自动捕获。
  - `lolhex/engine.py:1458-1483` 的 `shop_recommendations()` 虽然调用了 `item_rules.recommend_augment_synergy_items()`，但结果只放进返回字段，**不改变 `next_recommended_id` 与商店高亮**。
  - **关键发现**：实机 4K 截图 `友方是识别错误.png` 显示，Tab 记分板最左/最右外侧两列清晰排列着 10 名玩家每人 4 格海克斯图标（巨魔栏可直接看到心之钢系海克斯图标）。
- **修改方案**：
  1. **打通已选海克斯捕获**：
     - 在 `lolhex/vision/scoreboard.py` 中新增我方所在行的 4 格海克斯图标识别（复用内置 `augment_icons.json`），增量写入 `Engine.state["picked_augments"]`；
     - 在悬浮窗保留快捷手动补充/清除已选海克斯的兜底入口（可选轻交互）。
  2. **接入统一排序引擎（阶段门控）**：
     - 改造 `shop_recommendations()`（或抽离纯函数模块 `lolhex/build_plan.py`）：当 `picked_augments` 命中 `item_knowledge.json` 的强装备联动海克斯（如「钢化你的心」→ 心之钢/无终恨意/狂徒；「珠光护手」「双刀流」「易损」→ 暴击/法爆/攻速等）时，直接提权对应核心装或切换到对应流派路线，驱动 `next_recommended_id`、商店绿框高亮与分类导航指引。
     - 严格保留 `source="hybrid"` / `source="rule"` 与 `disclaimer="规则推荐 · 非统计结论"`。

---

### 3. 校准敌方针对防装池（符合大乱斗实战出装习惯）

- **现状根因**：
  - `lolhex/data/item_knowledge.json` 的 `counter_scenarios.anti_ad_burst_cc.items_by_role.tank` 将 `2502 无终恨意` 排在第 1 位；
  - `counter_scenarios.anti_ap_burst_poke.items_by_role.tank` 仅有 `2504 败魔` 和 `4401 自然之力`，缺少 `3065 振奋铠甲（绿甲）`。
- **修改方案**：
  - 更新 `lolhex/data/item_knowledge.json`（及对应生成脚本若存在）：
    - **敌方 AD 多（坦克/前排）**：优先 **兰顿之兆（`3143`）/ 荆棘之甲（`3075`）/ 冰霜之心（`3110`）**，取消无终恨意作为纯抗 AD 首推；
    - **敌方 AP 多（坦克/前排）**：优先 **败魔（`2504`）/ 振奋铠甲（`3065`，绿甲）/ 自然之力（`4401`）**；
    - **敌方肉多**：保持穿甲弓（多米尼克领主的致意 / 凡性的提醒）与百分比灼烧/穿透装。
  - 结合 `BUILD_DATA_AND_ADAPTIVE_ALGORITHM.md` 评审结论，在重排打分时加入**阶段门控**：前 1–2 件优先保护英雄核心装（仅允许 800g 重伤小件等插队提示），第 3 件起放开敌方针对防装权重，防止 ADC/法师第 1 件就推荐纯防装。

---

### 4. 游戏内悬浮窗精简 + 去掉大灰框 + 透明度可调

- **现状根因**：
  - `lolhex/ui/overlay.py:1155-1178, 1970-2021`：`mate_bar`（队友栏）在局内 `phase == "ingame"` 仍占位显示；
  - `lolhex/ui/overlay.py:1681-1685`：阵容栏输出冗长的 `双边分析（规则·非统计）：优先保xx...` 文本；
  - `lolhex/ui/buildview.py:59-71` 与 `lolhex/ui/overlay.py:2035-2067`：局内仍显示**召唤师技能**（及来源日期）和**推荐海克斯**；
  - `lolhex/ui/overlay.py:1055-1056`：外层 `QWidget#body` 带有大灰底与外边框，内部卡片又有 `QFrame#ovCard`，形成双重套框。
- **修改方案**：
  1. **队友栏（`mate_bar`）**：
     - **选人阶段（`phase == "client"`）与对局结束/大厅（含桌面主窗口）**：保留队友栏与一键「避坑」标记，方便赛后拉黑及下把选人预警；
     - **游戏局内（`phase == "ingame"`）**：隐藏 `mate_bar`，不占用局内空间。
  2. **阵容栏（`enemy_bar`）**：
     - 删除 `双边分析：优先保xx...` 等冗长说明文字，仅保留简洁的「我方 / 敌方英雄名 + 关键标签（如 `[多物理]`、`[多法伤]`、`[多坦克]`、`[高回复]`、`⚠优势`）」。
  3. **出装栏（`info_card`）**：
     - `buildview.lines()` 新增参数（如 `show_summoners: bool = True`），局内调用时传 `show_summoners=False`（选人阶段保持显示）；
     - 移除悬浮窗内的 `推荐海克斯：...` 行。
  4. **去掉大灰框 + 透明度可调**：
     - 去掉外层 `QWidget#body` 的大灰底与外边框（`background: transparent; border: none`），只保留内部各小卡片独立紧凑悬浮；
     - **注意守住既有测试不变量**：保留 `ControlPanel.PANEL_BG["standard"] == "#101318ee"` 类属性定义，不破坏回归测试；
     - 在悬浮窗底部提供**透明度调节控件**（紧凑滑块或精细档位如 `25% / 45% / 65% / 85% / 100%`），实时控制内部卡片背景 alpha 并持久化到 `settings`（如 `overlay_opacity`）。

---

### 5. 修复局内悬浮窗 / 布隆浮球图标无法拖动

- **现状根因**：
  - `lolhex/ui/overlay.py:1069-1106` 的 `ControlPanel` 未实现鼠标拖拽事件，`self.btn` 仅绑定 `clicked -> _click_toggle`；
  - `Overlay._tick()`（`lolhex/ui/overlay.py:2255`）每 `250ms` 调用 `self.panel.place(rect, ...)`，将悬浮窗强制拉回 `top-right` / `top-left` 固定坐标。
- **修改方案**：
  1. 给布隆浮球按钮 `self.btn`（通过事件过滤器或自定义按钮子类）增加拖拽手势判定：
     - 按下并移动距离 `< 5px` → 正常触发 `_click_toggle`（展开/收起，不抢游戏焦点）；
     - 按下并移动距离 `≥ 5px` → 进入拖动模式，实时移动浮球窗口并同步调用 `_place_body()` 让展开的详情面板跟随移动，松开时不触发收起/展开。
  2. 记录浮球相对目标游戏窗口的自定义归一化坐标/偏移（如 `settings.overlay_custom_pos: list[float] | None`），`place()` 在游戏内优先使用自定义位置并限制在游戏窗口边界内，不再弹回原角落；提供复位入口（如右键浮球或设置页「重置浮窗位置」）。

---

### 6. 游戏内悬浮窗新增「跳过」装备功能

- **交互位置（已确认）**：放在**悬浮窗内**（商店 OCR 层 `ShopLayer` 保持全鼠标穿透，绝不拦截商店点击）。
- **修改方案**：
  1. `Engine.state` 新增单局临时集合 `skipped_items: set[str]`（每次新开局 / 切换英雄时自动清空），并提供 `engine.skip_recommended_item(item_id)` 与 `engine.reset_skipped_items()`。
  2. `shop_recommendations()` 计算 `next_recommended_id` 时跳过 `owned | skipped_items`，自动顺延到下一件合法推荐装，并**同步更新商店绿框高亮、直属合成件路径与商店分类导航指引**。
  3. 悬浮窗出装卡片中，在当前推荐装/合成件行旁增加紧凑的 **`跳过`** 按钮（当存在已跳过装备时显示 **`恢复`** 链接/小按钮）。
  4. **为第 7 项预留本地事件钩子**：每次触发跳过或局内购买完成时，记录脱敏的结构化内存事件（`patch, hero_id, picked_augments, enemy_tags, skipped_item_id, bought_items`），方便后续直接接统计上报模块。

---

## 二、同步纳入的基础数据优化（来自 `BUILD_DATA_AND_ADAPTIVE_ALGORITHM.md` 评审）

可在本次或紧接着的一轮迭代中顺手完成，投入极低、收益高：

1. **修复 `core_builds[0]` 排序**：在 `lolhex/data/public.py` 对 `core_builds` 按 Wilson 下界重排（解决 `P0_BUILD_AUDIT.md` 发现的艾希、厄加特等 9 个英雄首选三件套非统计最优的问题）。
2. **装备等价/别名表下沉**：把 `lolhex/engine.py:1423-1436` 的 `_EQUIV_ITEMS` 抽离到 `lolhex/data/public.py` 统一管理。

---

## 三、后续迭代规划（不阻塞本次 `test.20` 出包）

### 7. 玩家实际出装学习与自建服务器上报统计

- **目标**：利用玩家局内的「跳过」选择与最终实际购买装备，持续优化出装推荐权重与统计数据。
- **采集口径（严格合规、脱敏）**：
  - 仅采集：`patch`、英雄 ID、已选海克斯 ID 列表、敌方阵容标签/英雄集合、跳过的装备 ID、最终实际购买的装备序列（不采集任何召唤师 ID、游戏名、聊天记录、账号凭据）。
  - **默认关闭（opt-in）**：在设置页提供开关与自建服务器 Endpoint 配置，开启后于对局结束时异步上报聚合记录；服务端定期汇总反哺各英雄/场景下的推荐权重。

---

## 四、执行纪律与验收标准（给后续 Agent 的必读检查项）

1. **分支与双推**：在功能分支修改提交，使用 `git push origin <branch|tag>` 一条命令双推 GitHub 与 NAS GitLab（严禁直接改 `main`）。
2. **红线不变**：绝不新增 LCU 写操作、SGP token、2999 端口、进程内存读取或模拟按键。
3. **测试回归**：
   - 完整运行 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q`，确保既有 1307+ 用例全绿（仅允许 Windows-only 用例 skipped）；
   - 新增单测覆盖：
     - Tab 记分板右列为我方时的自动左右互换（可用 `友方是识别错误.png` 校验）；
     - 联动海克斯（如钢化你的心）改写 `next_recommended_id`；
     - AD 多/AP 多新防装优先级；
     - 局内隐藏 `mate_bar`、召唤师技能、推荐海克斯及大灰框；
     - 浮球拖拽位移判定（`<5px` 切换、`≥5px` 拖动且保存位置）；
     - 「跳过」装备顺延与新开局清空。
4. **UI 测试不变量**：
   - `MainWindow.tabs` 索引保持 `0=出装, 1=海克斯, 2=设置, 3=英雄排行`；
   - `ControlPanel.PANEL_BG["standard"] == "#101318ee"`；
   - `MainWindow` 内不出现含「底色」或「背景」字样的 `QLabel`；
   - `test_overlay_is_pixel_identical` 保持通过。
5. **出测试包**：合并后打 **`test.20`** 标签并 `git push origin test.20` 触发 GitHub Actions 便携版打包。
