# 第一阶段收尾与 `test.25` 交接记录

- **日期**：2026-12-06
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`ca29102`（`test.24`）→ **目标标签**：`test.25`

---

## 一、`test.25` 收尾修复清单

1. **修复选人界面带符号队友（如 `7宗罪、懒惰#52532`）丢战绩**：
   - **根因**：聊天框 OCR 漏掉顿号 `、` 后占满 4 个槽位，`_merge_teammate_entries()` 合并后 `order[:4]` 截断了 LCU 拉到的真实队友条目与战绩。
   - **改动**：[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py) `_merge_teammate_entries()` 改为 **LCU 权威条目优先排前**，并按 `#编号` 后缀合并去重，彻底杜绝截断丢战绩。
2. **修复选人顶部红色避坑横幅压住 1 号位队友卡片**：
   - **改动**：[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py) `ChampSelectLayer` 记录左侧队友卡片最大右边界，红色横幅自动右移避让。
3. **商店「命运之武器 / 海克斯联动」接入 `hero_augment_items.json` 并改为紫色独立框**：
   - **根因**：`shop_recommendations()` 此前未消费 `hero_augment_items.json`，导致拿了 `命运之武器 (3081)` 后，风暴狂涌（含法穿属性）被敌方 `enemy_tank_heavy` 误标成黄色 `针对·打肉`。
   - **改动**：[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py) 接入 `store.augment_items(hid, aid)` 注入高优先级海克斯联动项；[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py) `ShopLayer` 为 `augment_*` 单独绘紫色框并标 **`命运武器` / `钢化你心` / `海克斯联动`**，彻底与黄色敌方针对装区分。
4. **敏感信息清理**：
   - 清理 [lolhex/ui/cards.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/cards.py) 占位符中的内网 IP，生产代码 `lolhex/` 已零密钥、零私网 IP、零个人用户名。

---

## 二、第一阶段核心能力收尾汇总（`test.15` → `test.25`）

- **选人阶段**：本机只读 LCU（支持国服 0 字节 `lockfile` 自动回退 `Win32_Process` + Windows `uac_admin=True` 默认管理员启动）、左侧队友近 20 把胜率/KDA/常用前 3 英雄、避坑重逢/低胜率预警、阵容短板分析与补位建议。
- **局内出装与商店**：三端单一真源（`unified_core_builds`）、出门装 1500g 预算最多 2 件、浮窗多路线一键切换所见即所框、独立「⏭ 跳过 / ↺ 恢复 / ✕ 取消推荐」按钮栏、紫框海克斯联动与黄框敌方针对（`针对·重伤/破盾/魔抗/护甲/打肉`）、4K/2K 字号自动适配、第三栏去黑边、防周期性重绘微闪。
- **赛后闭环**：赛后大厅自动保留上局队友，支持一键避坑/拉黑与记胜负。

---

## 三、第二阶段规划（新仓库迁移后主线）

1. **仓库拆分与脱敏迁移**：
   - 迁移到公开新仓库前，仅需脱敏文档/脚本中的内网地址（`AGENTS.md`、`Jenkinsfile`、`docs/ENVIRONMENT.md`、`scripts/mirror_data.py`、`scripts/sync_gitlab.sh`），`lolhex/` 主代码已无任何密钥或私网信息。
2. **数据维护与上游自动同步**：
   - 分批整理海克斯 × 装备联动规则（`scripts/item_knowledge_rules.json`），依托 `scripts/sync_all_data.py` + `scripts/update_item_knowledge.py` 在上游更新时一键同步与校验。
3. **商店识别速度与准确性深化**：
   - 进一步缩短开店首帧耗时、优化滚动/暗灰/带角标装备召回率与海克斯 × 装备实时重排打分算法。
4. **验收**：`tests/test_test15_fixes.py`、`tests/test_test20_fixes.py`、`tests/test_lcu_readonly.py`、`tests/test_theme.py` 共 **26 passed**。
