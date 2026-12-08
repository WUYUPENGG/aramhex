# `test.32` 修复与优化记录（破盾巨蛇之牙/四定位重伤、前排分类校准、修复循环往复误联动、局内浮窗精简）

- **日期**：2026-12-08
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`test.31`（提交 `fdaceab`）→ **目标标签**：`test.32`（`1.3.0-test.32`）
- **实机证据**：
  - 截图：`\\192.168.31.159\project\aramhex\资料\20261208-225248-373-三选一.png`
  - 日志：`\\192.168.31.159\project\aramhex\资料\aramhextest28.log`

---

## 一、本轮 5 项问题定位与修复详情

### 1. 修复海克斯误联动推荐「朔极之矛（`3161`）/ 无穷饥渴（`2517`）」
- **实锤根因**：截图中玩家（凯隐）选了 `1068 循环往复`（通用技能急速海克斯），而 `scripts/item_knowledge_rules.json` 的 `burn_haste` 将 `1068`/`1388`/`1030`/`1058` 与 `3161`/`2517` 宽泛绑定，且 `lolhex/item_rules.py:820` 给了 `priority_override=True`，导致直接劫持凯隐的常规核心装和针对装。
- **具体改动**：
  - `scripts/item_knowledge_rules.json` → 重建 `lolhex/data/item_knowledge.json`：`burn_haste` 精简为纯灼烧联动（仅 `1045 炼狱导管` → `2503`/`6653`），彻底移除 `1068`/`1388`/`1030`/`1058` 及 `3161`/`2517`；
  - `lolhex/item_rules.py`：宽泛流派联动默认 `priority_override=False`（仅强绑定如 `1152 钢化你心`、`3081 命运之武器`首件、`1996 升级：耀光` 等 13 类升级池允许提权覆盖顺位）。

### 2. 强化破盾（巨蛇之牙）与按己方属性精准匹配重伤 + 全局护盾奇遇一键开关
- **实锤根因**：
  1. `anti_shield` 触发池缺少亚索(`157`)/永恩(`777`)/常见护盾装备（盾弓 `6673`、饮魔刀 `3156`、炽天使 `3040`、凛冬 `3119`、星蚀 `6692`），且 `recommend_rule_items()` 过滤掉选取率 `< MIN_PICK` 的装备导致 AD/战士常漏推 `6695 巨蛇之牙`；
  2. `anti_heal` 原先将 `6609`/`3165` 放在 `avoid_early_complete` 导致战士与法师无法推荐各自属性的重伤成装；且 `_role_buckets()` 先判 `assassin` 再判 `mage`，会导致阿狸等法系刺客误入 `ad` 桶；
  3. 浮窗原先将多条规则的装备混拼在第一条理由后，造成 `厚护盾 → 巨蛇之牙、凡性的提醒、玛莫提乌斯之噬` 的错位文案。
- **具体改动**：
  - `scripts/item_knowledge_rules.json` + `lolhex/item_rules.py`：
    - 补齐 `anti_shield` 护盾英雄/盾装及 `fighter`→`6695 巨蛇之牙` 映射；
    - 补齐 `anti_heal` 四定位严格属性重伤成装：**射手/物理刺客→`3033 凡性的提醒`**、**战士→`6609 炼金朋克链锯剑`**、**法师/法刺→`3165 莫雷洛秘典`**、**纯坦克→`3075 荆棘之甲`**，并在 `_scenario_preferred_items()` 命中主定位分桶即锁定不混入次分桶；
    - 新增 `SOLO_HIGH_HEAL_ENEMIES`（剑魔 `266`、蒙多 `36`、索拉卡 `16`、吸血鬼 `8`、乌鸦 `50`、塞拉斯 `517`、狼人 `19`、贝蕾亚 `233`、扎克 `154`）与 **AP 赵信(`5`)/AP 狗熊(`106`)** 出 AP 装变体检测，单核即触发重伤；
    - 专精针对装即使常规选取率低也允许注入 `items_out` 在商店高亮；
  - `lolhex/engine.py` + `lolhex/ui/overlay.py`：新增 `global_shield_encounter` 状态与浮窗敌方栏 **`🛡全局盾`** 一键按钮（应对「死亡掉蜡烛全队套盾」等全局护盾海克斯），并将浮窗规则提示改为按各自规则分项展示（如 `破盾→巨蛇之牙 ｜ 重伤→炼金朋克链锯剑`）。

### 3. 修复「剑圣、赵信等轻装战士被误判为前排」
- `lolhex/team_comp.py` + `lolhex/item_rules.py`：新增 `NON_FRONTLINE_FIGHTERS` 与 `is_true_frontline(roles, hero_id)`，排除剑圣(`11`)、赵信(`5`)、凯隐(`141`)、亚索(`157`)、永恩(`777`)、剑姬、佛耶戈、蛮王、武器等轻装战士/切入位，仅真正承伤坦克/重装计为「前排」。

### 4. 局内浮窗两项 UI 精简
- `lolhex/ui/overlay.py`：
  - 将手动搜索英雄输入框封装为 `search_box`，**对局中识别到英雄后自动隐藏**（防打团误触鼠标与抢焦点；选人期或未识别英雄时仍保留兜底）；
  - `_sync_enemy_bar()` **去掉「我方(5): ...」行**，只保留更有价值的敌方实时阵容、标签、发育优势与 `[Tab实时]`。

---

## 二、5 道门禁回归验收

- **Gate 1–4 快速门禁**（`.venv/bin/python scripts/run_regression.py --fast`）：`66 + 78 + 4 + 117 = 265 passed`（23.6s，0 失败）
- **Gate 5 全量套件**：`1367 passed, 18 skipped`（0 失败）
- **新增专项单测**：`tests/test_test32_counter_comp_and_ui.py`（5 项，并已加入 Gate 1 强制门禁）
