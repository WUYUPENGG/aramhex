# 第二阶段首版交付与修复记录（`test.26`）

- **日期**：2026-12-06
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`test.25`（提交 `95279b1`）→ **目标标签**：`test.26`（`1.3.0-test.26`）
- **背景与授权**：用户明确同意放宽本机只读边界，允许接入拳头官方公开的本机 `127.0.0.1:2999` Live Client Data API（仅只读 `GET`，可在设置页一键关闭），用于局内实时面板属性读取、暴击溢出预警、750g 属性铁砧建议及商店已购装备精准融合；同时补齐「升级：耀光」等 13 类装备池升级海克斯的按英雄适配联动。

---

## 一、本轮完成项

### 1. 本机 `127.0.0.1:2999` 纯只读实时属性客户端（合规硬护栏）
- **新增文件**：`lolhex/live_client.py`
- **实现细节**：
  - 代码级硬编码白名单 `ALLOWED_LIVE_PATHS = {"/liveclientdata/activeplayer", "/liveclientdata/playerlist"}`，任何非白名单路径直接抛出 `LiveClientReadOnlyError`。
  - 仅发送纯只读 `GET`，强制 `trust_env=False`（直连本机不绕系统代理），超时 `0.6s` + 失败退避 `2.5s`，绝不阻塞 UI 或商店识别线程。
  - `parse_active_player()` 统一解析 AD、AP、攻速、暴击率（自动兼容 `0..1` 与 `0..100` 两种口径）、双抗、最大生命、技能急速、当前金币与等级。
  - `parse_player_list()` 提取当前玩家的精确已购装备 ID（自动过滤 `2052` 魄罗佳肴与 `3340/3363/3364` 饰品眼）及敌方实时装备/KDA 摘要。
- **配置与红线更新**：
  - `lolhex/config.py` 新增 `live_client_readonly: bool = True`（未复用历史已删字段 `use_liveclient`）。
  - `lolhex/ui/mainwindow.py` 设置页新增勾选框「本机 2999 只读实时属性（暴击溢出提醒/属性建议）」。
  - `AGENTS.md` 规则 16 同步更新，明确只读 `2999` 的 2 条路径白名单与严禁写操作/读内存/注入的红线。

### 2. 暴击溢出预警 + 750g 属性铁砧/属性海克斯优先级建议
- **新增文件**：`lolhex/live_stats_advisor.py`
- **接入位置**：`lolhex/engine.py`（`_observe_once`、`update_live_stats`、`shop_recommendations`、`_reevaluate`）、`lolhex/ui/overlay.py`（`BadgeLayer`、`ShopLayer`、`ControlPanel`）
- **实现细节**：
  - **暴击溢出预警**：当实时面板暴击率 + 候选暴击（默认 `+25%`）> `100%` 且玩家未持有 `1336 升级：无尽之刃`（暴击溢出转暴伤）时：
    - 三选一海克斯卡片（`BadgeLayer`）对 `CRIT_GRANTING_AUGMENTS`（含 `1047 关键暴击`、`1048 珠光护手`、`1077 灵魂虹吸`、`1080 会心防御`、`1092 易损`、`1118 会心治疗`、`1328 暴击律动`、`2010 双发快射`、`3123 珠光手镯` 等）附加 `⚠ 暴击溢出` / `⚠ 暴击已满` 提醒；
    - 商店推荐（`ShopLayer`）对未购暴击装（`CriticalStrike`）标出琥珀色边框与 `⚠暴击溢出` 提示；
    - 浮窗详情卡（`ControlPanel`）同步展示完整暴击溢出提醒。
  - **750g 属性锻造优先级建议**：依据实时面板 AD/AP/攻速/暴击/血量/双抗与英雄定位，自动判定当前流派（主法强流 / 暴击物理流 / 攻速物理流 / 前排坦度流 / 功能辅助 / 物理战士），给出前 3 项优先属性，并在暴击已满或攻速接近上限时自动剔除并提示避开。
  - **商店已购装备精准融合**：`shop_recommendations()` 自动融合 2999 返回的 `owned_items`，关店或图标遮挡/冷却时也能 100% 精准识别已购装备。

### 3. 装备池升级海克斯联动（如 `1996 升级：耀光` 按英雄出装几率选最适配装备）
- **涉及文件**：`scripts/item_knowledge_rules.json`、`scripts/update_item_knowledge.py`、`lolhex/data/item_knowledge.json`、`lolhex/item_rules.py`、`lolhex/engine.py`、`lolhex/ui/overlay.py`
- **实现细节**：
  - 在 `scripts/item_knowledge_rules.json` 新增 `item_pool_synergies`（覆盖 `1996 升级：耀光`、`1319 升级：献祭`、`1318 升级：中娅`、`1320 升级：收集者`、`1336 升级：无尽`、`1338 升级：狂妄`、`1340 升级：米凯尔`、`1379 升级：花晓`、`1411 升级：反甲`、`2140 升级：贪欲`、`2143 升级：焚天`、`2157 升级：死舞`、`3150 升级：风暴` 共 13 类官方升级海克斯）。
  - 同时将 `test.20` 校准过的坦克防装池（`anti_ad_burst_cc`：`3143/3075/3110`；`anti_ap_burst_poke`：`2504/3065/4401`）同步回规则源 `scripts/item_knowledge_rules.json`，保证重跑 `scripts/update_item_knowledge.py` 不再产生回归。
  - `item_rules.recommend_augment_synergy_items()` 在拿到 `1996 升级：耀光` 时，按当前英雄的出装统计（`pick × win`）从耀光成装池（`3078 三相` / `3100 巫妖` / `6662 冰拳` / `3508 夺萃` / `2510 黄昏与黎明`）自动挑选最适配 1 件；若已拥有池中任意一件，则不再重复催促。
  - 商店框选（`ShopLayer._counter_badge`）优先展示专属紫色标签（如 `升级耀光`、`升级献祭`、`升级中娅`）。

---

## 二、验收与不变量检查

- **新增单测**：`tests/test_phase2_live_and_pool.py`（6 个用例：2999 路径白名单、面板与装备解析、暴击溢出与 `1336` 豁免、750g 属性建议流派排序、`1996 升级：耀光` 按法师/战士自动选装与已购去重、`Engine` 融合 2999 已购装备与暴击溢出标记）。
- **测试结果**：
  - 定向回归（含 `test_phase2_live_and_pool.py`、`test_test20_fixes.py`、`test_theme.py`、`test_p0_recognition_protocol.py`）：`28 passed`
  - 全量回归（`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q`）：`1350 passed, 18 skipped`（0 失败）
- **不变量守卫**：
  - `test_overlay_is_pixel_identical` 通过（未进局内 / 无 2999 数据时浮窗零像素变化）。
  - `AGENTS.md` 规则 16 严格只读白名单守住，未引入任何客户端写操作、内存读取或注入。

---

## 三、后续规划（第二阶段后续）

1. **实机验证 `test.26`**：确认国服局内 `127.0.0.1:2999` 实时读取、`1996 升级：耀光` 紫色框选、暴击溢出提醒与 750g 属性建议展示效果。
2. **数据维护自动化**：将 `scripts/update_item_knowledge.py` 接入上游数据更新流水线，并在上游新版本发布时自动校验装备 ID / 海克斯 ID 有效性。
3. **商店识别提速**：利用 2999 已购装备结果在部分帧跳过冗余 HUD 底部装备栏识别，进一步降低商店扫描耗时。
