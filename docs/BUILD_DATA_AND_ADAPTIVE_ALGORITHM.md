# 海克斯大乱斗：出装数据获取与实时自适应推荐调研

> 调研日期：2026-12-05  
> 数据基线：`aramhex-data` seq24 / 16.23，35,856,464 场有效对局  
> 范围：只讨论“截屏识别 + 聚合数据”的合规路线；不接 LCU 写接口、不借 SGP token、不碰 2999/进程内存。  
> 相关文档：[`VEYRA_DATA_ACQUISITION.md`](VEYRA_DATA_ACQUISITION.md)、[`AUGMENT-ITEMS.md`](AUGMENT-ITEMS.md)、[`ROADMAP.md`](ROADMAP.md)

---

## 0. 结论先行

1. **总体高胜率出装的数据已经够用，不需要从零采集。** 上游数据有 35.8M 场样本，`core_builds.json` 从中聚合出 511 条有序三件套；掌盟 101 的公开页面还能补齐全六件、出门装、鞋子和首件。现在缺的是**统一口径**，不是缺局数。
2. **实时条件出装的公开数据不够。** 需要三类新表：`英雄 × 海克斯 × 装备`、`英雄 × 敌方流派 × 装备`、`当前状态 → 下一件`。最现实的办法是让上游从原始对局里多聚合几张表；次优是自建 opt-in 众包；**不要走 SGP**。
3. **算法不要做成端到端黑盒。** 用两层：先选“流派/核心三件”（数据驱动），再按敌方威胁、已选海克斯、经济和时间重排 1–3 个情境位（分层贝叶斯 + 规则）。这样样本需求从“百万格”降到“几十格”，也可解释。
4. **先做不需要新数据的“混合重排”，就能明显超过现有软件。** 现在 `item_rules.py` 的敌方/海克斯规则只加提示，不改变 `next_recommended_id`；把它改成统一打分排序即可。
5. **合规边界要先说清楚。** Riot 公开 Match-V5 对 `queue 2400` 返回 403/空，且明确禁止展示海克斯胜率；SGP 能取到 queue 2400，但违反本项目 `AGENTS.md` 第 16 条。国服数据只能走腾讯公开聚合、上游数据仓库、有授权的商业数据或自建众包。

---

## 1. 现有数据盘点：有什么、缺什么

### 1.1 已经有的

| 数据 | 规模/口径 | 能回答的问题 | 局限 |
|---|---|---|---|
| `heroes.json` | 173 英雄，35.8M 场 | 英雄总体胜率、出场率 | 只有总体，不分对局情境 |
| `hero_augments.json` | 173 × 237 | 英雄 × 海克斯胜率、样本量 | 相关关系，不是因果；只有结算时持有的海克斯 |
| `bands/*` | 娱乐/中分/前 5% | 分段的海克斯胜率 | 装备/三件套只有全体；前 5% 单格样本很小 |
| `core_builds.json` | 173 英雄、511 条有序三件套 | 前三件的**顺序**、胜率、选取率 | 只到第三件；不含海克斯/敌方条件 |
| `hero_items.json` | 173 英雄、108 件成装 | 单件成装胜率/选取率 | 结算持有，不能证明购买顺序；没有条件 |
| `hero_item_holdings.json` | 197 个装备 ID | 所有持有（含小件/升级件） | 更全，但同样没有顺序和条件 |
| `hero_augment_items.json` | 173 条，**全部是 3081 命运之武器** | 该海克斯的首件装备参考 | 其他 236 个海克斯没有装备表 |
| `core_builds` 前 5% | 当前 seq24 清单里**没有** `bands/high/core_builds.json` | 代码会回退到全体 | 与 `AUGMENT-ITEMS.md` 里 1.1.7 的描述不一致 |

几个具体数字：

- 511 条三件套里，507 条 ≥1,000 局，中位数 3,890 局；路线内部顺序有意义，不能按 ID 排序或去重。
- 108 件成装中，很多单件在单个英雄上只有几十到几百局；直接按原始胜率排序会被小样本带偏。
- 前 5% 分段有 27,725,771 人次（约占全部 358,564,640 人次的 7.7%）。平均到 173 英雄 × 237 海克斯 × 108 装备，每格只有约 **6 局**，不可能独立估计。
- 全部样本平均到 `英雄 × 海克斯` 约 **8,700 局**，但再乘 `装备` 就只剩约 **81 局/格**；分布还很偏，长尾格远低于均值。

### 1.2 真正缺的

**缺的不是“更多胜率”，而是“条件”。** 现在所有表基本是：

```
英雄 → 海克斯 → 胜率
英雄 → 三件套 → 胜率
英雄 → 装备 → 胜率
```

而玩家在局内需要的是：

```
英雄 + 已选海克斯 + 敌方实际装备/发育 + 当前经济/时间 + 已购装备
    → 下一件买什么
```

后者需要**购买事件**和**对局状态**，不是结算持有表能补出来的。具体缺三样：

1. **海克斯 × 出装的交互**：除了命运之武器，哪些海克斯会把英雄推向暴击、AP、坦克、on-hit、辅助装？
2. **敌方阵容 × 出装的交互**：对面多 AD/多 AP/多回复/多护盾/多坦克时，同一英雄的装备胜率如何变化？
3. **顺序/状态**：在已经出了两件、还剩 1,400 金币、对面 ADC 已经三件套时，下一件该买什么？

### 1.3 当前代码为什么“推荐不变”

看 `lolhex/engine.py:shop_recommendations()` 和 `lolhex/data/public.py:shop_item_stats()`：

- `items_out` 先按 `core_order` 排，再按选取率/胜率排；
- `next_recommended_id` 取“第一个没买、且有 order 的核心件”；
- `item_rules.recommend_rule_items()` 只给命中的装备加 `source="rule"` 和理由，**不改变顺序**；
- `recommend_augment_synergy_items()` 只产出提示，**不改变 `next_recommended_id`**；
- `hero_augment_items` 只有 3081，其他海克斯没有装备表。

所以现在的“敌方阵容”和“海克斯联动”更像说明文字，不是真正的重排。要解决用户说的“对面 AD 起来 / 全 AP / 回血高”，必须把规则、统计和当前状态放进**同一个打分函数**，而不是各算各的。

---

## 2. 目标数据模型

不要继续往 JSON 里堆“英雄→装备→胜率”。建议按四层组织，离线聚合、客户端只读小表：

```mermaid
flowchart LR
  A[原始对局] --> B[matches]
  A --> C[participants]
  A --> D[purchases]
  A --> E[state_snapshots]
  B --> F[聚合单元]
  C --> F
  D --> F
  E --> F
  F --> G[分层模型]
  G --> H[客户端小表]
```

| 层 | 关键字段 | 用途 |
|---|---|---|
| `matches` | match_id、patch、queue、duration、region、rank_band、win | 版本/分段/有效性 |
| `participants` | match_id、side、hero_id、rank_score、augments[6]、final_items[6]、KDA、伤害/承伤/治疗 | 结算口径 |
| `purchases` | match_id、participant、timestamp、item_id、gold、event_type | 顺序、下一件、经济 |
| `state_snapshots` | 每次购买/关键时间点的双方装备、海克斯、KDA、等级、金币、时间 | 条件建模 |

**最小可用版本**不需要全量快照，只要 `purchases` + `participants` 就能做“下一件”和“海克斯×装备”；`state_snapshots` 是后期做实时上下文模型才需要。

---

## 3. 数据源：哪些能走、哪些不能走

### 3.1 先排除两条“看起来能走”的路

#### Riot 官方 API

- `queueId 2400` 就是 `ARAM: Mayhem`（见 [Riot queues.json](https://static.developer.riotgames.com/docs/lol/queues.json)）。
- 但公开 Match-V5 对 event mode（`gameMode=KIWI`，queue 2400）返回 **403/空**；这不是 key 的问题，是官方行为。见 [Amberstone 的 SGP 客户端说明](https://github.com/Remus3/Amberstone/blob/main/core/sgp_client.py) 和 [Riot developer-relations #1154](https://github.com/RiotGames/developer-relations/issues/1154)。
- Riot 开发者政策还明确写着：**“Products cannot display win rates for Augments or Arena Mode items. This applies to all websites, applications and overlays.”** 见 [Riot Developer Portal - Game Policy](https://developer.riotgames.com/docs/lol#game-policy)。
- 结论：**官方 API 不适合做海克斯胜率/出装推荐**。即使拿到 production key，这类展示也在不允许列表里；它只能提供 Data Dragon/CommunityDragon 的静态资料，不能提供 Mayhem 的对局统计。
- 注意：当前项目已经展示海克斯胜率（数据来自腾讯/上游，不是 Riot API）。如果未来出海、上架 Riot 相关平台或申请 Riot 合作，需要重新评估这条政策；国服腾讯数据是否受同一条款约束，需法务确认。

#### SGP / LCU token

- SGP 的 `match-history-query` 确实把 queue 2400 当一等公民，能取到 event mode 战绩；上面的 Amberstone 代码就是例子。
- 但它需要从客户端拿 session token，属于“借客户端身份访问未公开服务”。这违反本项目 `AGENTS.md` 第 16 条，也有封号/法律风险。
- 结论：**不碰**。不要因为上游/竞品这么做就跟着做；先确认授权。

### 3.2 可用源对比

| 来源 | 覆盖 | 粒度 | 获取方式 | 稳定/合规 | 建议 |
|---|---|---|---|---|---|
| [`czgreat/aramhex-data`](https://github.com/czgreat/aramhex-data) | 国服 7 区，35.8M/周 | 英雄、英雄×海克斯、分段、三件套、单件持有 | GitHub raw，`latest.json` + SHA-256 | 稳定、文档化、CC BY-NC 4.0 | **主数据源** |
| 掌盟 101（`mlol.qt.qq.com`） | 国服，当前快照 | 英雄详情：全六件、三件核心、首件、鞋子、出门装、海克斯选取/评级、加点 | 公开网页接口，实测无登录态可访问 | 未公开协议、无历史、可能限流/变更；腾讯版权 | **补充源**，服务端缓存，先法务确认 |
| ARAMKit | 多服，45.4M 场 | 英雄/海克斯/装备胜率、高分段、分阶段、核心装、Win lift | 网站/桌面端，未见公开数据许可 | 商业竞品 | **基准/竞品**，不抓取 |
| [ARAMMayhem Data](https://arammayhem.com/data/) | 多服，按 patch | 英雄/海克斯**选取率**、组合、装备目录 | 公开 JSON/CSV，CC BY 4.0 | 明确不含胜率（Riot 要求） | 可做选取率先验/版本趋势 |
| OP.GG | 多服 | Mayhem 梯队、海克斯元数据 | 网页/客户端 API | 商业；无胜率 | 观察竞品，不依赖 |
| 自建众包 | 自己的用户 | 截图识别到的双方阵容、装备、海克斯、胜负 | opt-in 上传/本地聚合 | 可控，但慢、选择偏差 | **验证/补条件数据** |
| SGP（借客户端 token）/ 非白名单 LCU | 国服 | 原始战绩/时间线 | 客户端 token | 违反第 16 条 | **禁止** |

补充说明：

- **ARAMKit** 是目前最接近“理想形态”的竞品：45.40M 场、支持高分段、海克斯分阶段胜率、核心装 Win lift、装备协同标签。它的存在说明“条件统计”不是做不到，而是需要原始对局和建模能力。见 [ARAMKit](https://aramkit.com/en-US)。
- **ARAMMayhem** 的公开数据只有选取率，明确写着“Riot asks developers not to publish Mayhem win rates for augments”，这反向印证了合规约束。见 [ARAMMayhem Data](https://arammayhem.com/data/)。
- **OP.GG** 有 `/api/meta/aram-augments` 和 `type=aram_mayhem` 的梯队，但没有公开胜率；见 [leagueakari 的 OP.GG 审计](https://github.com/leagueakari/leagueakari/blob/5dcd424ffe36a513fb549fcc15affdbe38b0bcd0/docs/champion-data/opgg-audit-2026-11-15.md)。

### 3.3 推荐组合

**总体出装（第一部分）：**

1. 上游 `core_builds.json` 作为**有序核心三件**的主口径（前 5% 优先，没有就全体）。
2. 掌盟 101 的 `fuwen_hero_rank` 补**全六件、出门装、鞋子、首件**，并做交叉校验。
3. 上游 `hero_items.json` / `hero_item_holdings.json` 作为单件胜率/选取率的补充。
4. 所有展示统一成“相对英雄基准的 lift + 样本 + 选取率”，不再只显示原始胜率。

**实时条件出装（第二部分）：**

1. 先向上游提**聚合表需求**（见 3.5），这是成本最低、样本最大的路。
2. 上游短期给不了，就用“现有统计 + 规则 + 敌方画像”做混合重排；这能覆盖用户举的 AD/AP/回血/护盾例子。
3. 同时做 opt-in 众包，收集“真实购买顺序 + 敌方装备 + 海克斯 + 胜负”，用于验证和逐步替换规则。

### 3.4 掌盟 101 的具体可用字段

实测 `https://mlol.qt.qq.com/go/battle_info/odp_proxy/fuwen_hero_rank?championid=103`（2026-12-05）返回当前快照 `dtstatdate=20261204`，主要字段：

| 字段 | 内容 | 解析注意 |
|---|---|---|
| `itemover_rec` | 全六件套：`rank_items_pick_win` | 装备顺序可能是展示顺序，不一定是购买顺序 |
| `itemcore_json` | 三件核心：`id&id&id` + `winrate` + `showrate` | 顺序有意义，不能排序/去重 |
| `itemone_json` | 首件：`itemone`、`winrate`、`showrate` | `winrate: 5186` = 51.86%，是万分比 |
| `itemshoes` | 鞋子：`id$pick$win` | 0–1 比例 |
| `itemout` | 出门装：`id$pick$win`，多件用逗号 | 需要和商店/出门金币口径对齐 |
| `augment_json` | 海克斯按品质的选取率/评级 | 只有选取率/评级，没有胜率 |
| `skill_json` | 主加点和各加点序列的选取/胜率 | 可选，先不做 |

关键坑：

- 同一接口里混了 **0–1 比例、百分数、万分比**三种表示，不能用一个通用解析器。
- `itier` 等分段参数实测不改变响应；当前只有**全体**口径，没有高分段。
- 传 `dtstatdate` 也不改变结果；只有**当前快照**，没有历史，不能回测。
- 未公开协议、无稳定性承诺；建议只在服务端拉取、按天缓存、限频，不要客户端直连，也不要把原始响应重新分发。

### 3.5 给上游的数据需求（建议直接发这段）

> 我们不需要原始对局/PUUID，只要聚合表；每格给 `games/wins`，低于门槛的格合并或抑制。建议新增：

| 表 | 键 | 值 | 最小格 | 用途 |
|---|---|---|---|---|
| `build_archetypes.json` | 英雄 | 3–5 个流派：核心三件、鞋子、出门装、胜率、选取率、lift | 1,000 局/流派 | 总体出装总纲领 |
| `hero_augment_archetypes.json` | 英雄 × 海克斯 | 各流派占比、核心三件、胜率/lift、样本 | 200 局/格 | 海克斯改变流派 |
| `hero_enemy_items.json` | 英雄 × 敌方流派（AD/AP/坦克/回复/护盾） | 装备胜率/选取率/lift | 200 局/格 | 敌方针对出装 |
| `hero_next_items.json` | 英雄 × 状态桶（已出核心数、时间、经济、敌方流派） | 下一件装备计数 | 100 局/格 | 局内下一件 |
| `augment_pairs.json` | 英雄 × 海克斯对 | 组合胜率、相对单海克斯的交互 lift | 200 局/格 | 海克斯协同 |

要求：

- 只发聚合，不发对局 ID/PUUID/玩家名；小格抑制，避免反推。
- 每张表带 `patch`、`snapshot_at`、`band`、`method`、`min_games`，和现有 `latest.json` 一样做 SHA-256。
- 装备 ID 保留原始 ID；升级/合成/任务赠装按现有 `equipment` 口径清洗。
- 先做 20 个“会改变出装”的热门海克斯 + 5 类敌方流派，不要一上来铺 237 × 108。

### 3.6 自建众包的边界

如果上游不给条件表，众包是唯一能拿到“真实购买顺序 + 敌方装备 + 海克斯”的路，但要注意：

- **只采集合规可见信息**：结算记分板、商店、海克斯三选一、Tab 记分板；不读内存、不连 LCU/SGP。
- **opt-in + 本地聚合**：默认不上传；用户明确同意才上传脱敏后的聚合记录；不传 ID/名字/聊天。
- **样本偏差**：愿意开助手、愿意上传的玩家偏中高活跃；需要按英雄/分段/胜率做加权或分层。
- **量级**：1 万活跃用户 × 每周 10 局 = 10 万局/周；做“英雄 × 敌方流派”够用，做“英雄 × 海克斯 × 装备”仍然稀。所以众包适合验证，不适合单独做先验。

### 3.7 P0 取数与校验顺序

1. **上游主表**：读 `https://raw.githubusercontent.com/czgreat/aramhex-data/main/latest.json` → 按 `path` 下载 `core_builds.json`、`hero_items.json`、`hero_item_holdings.json`、`hero_augment_items.json`，逐个核对 SHA-256；现有 `scripts/update_data.py` 已经做了这件事。
2. **掌盟补充**：对 173 个英雄各取一次 `fuwen_hero_rank`，按天落盘原始 JSON + 解析结果；服务端限频、缓存 24 小时，失败不覆盖上一份。
3. **ID 对齐**：建立 `上游 ID ↔ 掌盟 ID ↔ 客户端 item_metadata` 映射；先处理模式专属 ID、升级件（3040/3042/3121/2530）、鞋子、打野/辅助装。
4. **口径对齐**：把“全六件/三件核心/首件/鞋子/出门”分开；确认哪些是胜率、哪些是选取率、哪些是万分比。
5. **差异报告**：对每个英雄比较上游三件套和掌盟三件核心的重合度、胜率差、样本差；差异大的先人工看，不要直接混表。
6. **冻结基线**：把这次结果打成 `build_archetypes` / `item_lift` 的第一版，后续所有改动都跟它对比。

第 2 步开始前先确认腾讯侧使用条款/授权；没有明确许可就只做内部验证，不进入公开发布包。

**执行结果（2026-12-05）**：173/173 个英雄成功比对，ID 未知 0；41 个英雄首选三件套顺序完全一致、56 个集合一致；实际用到的别名是 `2530`（11 个英雄）和 `3121`（9 个英雄）。另发现 **9 个英雄的 `core_builds[0]` 不是 Wilson 下界最高**，其中 4 个是不同装备集合；P1 不应无条件把 `core[0]` 当第一推荐。详见 [`P0_BUILD_AUDIT.md`](P0_BUILD_AUDIT.md)。

---

## 4. 第一部分：总体高胜率出装

### 4.1 先把四种“出装”分开

| 类型 | 定义 | 顺序 | 数据来源 |
|---|---|---|---|
| 出门装 | 开局 500–1,100 金币的购买 | 不重要 | 掌盟 `itemout`、上游 `core_builds` 的 start 逻辑 |
| 核心三件 | 前三件传说装 | **重要** | 上游 `core_builds`、掌盟 `itemcore_json` |
| 全六件 | 最终六格 | 不重要 | 掌盟 `itemover_rec`、上游 `hero_items` |
| 情境位 | 第 4–6 件/替代件 | 按局势 | 条件表 + 规则 |

不要把“全六件”当成“购买顺序”，也不要把“核心三件”当成“最终神装”。`core_builds` 的价值就是它保留了顺序；`itemover_rec` 的价值是完整度和当前版本覆盖。

### 4.2 指标：原始胜率不够，用 lift + 置信下界

对英雄 `h`、路线/装备 `i`：

$$
\text{lift}_i = \hat p_i - \hat p_h
$$

其中 $\hat p_i = w_i/n_i$，$\hat p_h$ 是同英雄、同分段、同版本的基础胜率。

排序不要用 $\hat p_i$，用 Wilson 下界或贝叶斯后验下界：

$$
\text{LCB}_i =
\frac{\hat p_i + \frac{z^2}{2n_i} - z\sqrt{\frac{\hat p_i(1-\hat p_i)}{n_i} + \frac{z^2}{4n_i^2}}}
{1 + \frac{z^2}{n_i}}
$$

贝叶斯平滑（当前海克斯评分已在用，装备也可以复用）：

$$
\tilde p_i = \frac{w_i + k \hat p_h}{n_i + k}
$$

`k` 取 300–1,000；装备比海克斯更吃阵容，建议 500–1,000。小样本不要靠“显示样本少”糊弄，应该在排序阶段就收缩。

**实测例子**：173 个英雄里，有 **19 个**英雄的“第一名三件套”会在“原始胜率排序 → Wilson 下界排序”之间发生变化。比如英雄 268：

| 路线 | 局数 | 原始胜率 | Wilson 下界 |
|---|---:|---:|---:|
| `3115,6653,3089` | 1,350 | 56.67% | 54.0% |
| `3115,4645,3089` | 11,713 | 55.41% | 54.5% |

原始胜率会把小样本路线排到第一；下界不会。这只是统计修正，不代表后者一定更强，但至少不会把噪声当结论。

### 4.3 选取率和胜率要一起看

至少画成四象限：

| | 高胜率 | 低胜率 |
|---|---|---|
| **高选取** | 版本答案（优先展示） | 热门陷阱（提示“不一定适合”） |
| **低选取** | 绝活/情境（必须看样本和阵容） | 不推荐 |

例子：英雄 360 有一条 38.5% 选取率、47.3% 胜率、20,072 局的路线。它很流行，但胜率并不高；如果只看“大家都在出”就会误导。反过来，低选取高胜率的路线可能是绝活、特定阵容，或者只是样本少。

### 4.4 分段：不要切成三份独立模型

前 5% 的 `英雄 × 海克斯 × 装备` 每格平均只有 6 局，独立建模必然过拟合。建议：

- **部分池化**：`θ_{h,b,i} ~ N(μ_{h,i}, σ_b²)`，让分段估计向英雄总体收缩；分段样本足够时才保留差异。
- **展示回退**：前 5% 有 ≥1,000 局的路线才标“前 5%”，否则标“全体”并说明；不要静默混用。
- **分段只影响“差异大”的维度**：英雄强弱、节奏、团战时长差异大；同一英雄的装备顺序差异通常小于英雄差异。当前 `recommend.py` 对海克斯的分段综合逻辑（`band_blend`）可以扩展到装备，但 `K` 要重新估。

### 4.5 输出表设计

建议新增两张客户端小表（保持现有 `latest.json` 风格）。下面的 JSON 只是**字段示例，不是实际推荐数据**：

`build_archetypes.json`：

```json
{
  "patch": "16.23",
  "heroes": {
    "103": {
      "archetypes": [
        {
          "id": "ap_burst",
          "label": "AP 爆发",
          "core": ["6655", "4645", "3089"],
          "boots": "3020",
          "start": ["1056", "2003"],
          "games": 120000,
          "wins": 65000,
          "lift": 0.021,
          "pick": 0.31,
          "band": "all",
          "augment_affinity": {"1030": 1.8, "2132": 1.4},
          "enemy_fit": {"ap": 0.9, "ad": 1.0, "tank": 0.7}
        }
      ]
    }
  }
}
```

`item_lift.json`：

```json
{
  "103": {
    "6655": {"games": 120000, "wins": 65000, "lift": 0.021, "pick": 0.31, "low_sample": false},
    "3165": {"games": 4200, "wins": 2142, "lift": -0.008, "pick": 0.011, "low_sample": false}
  }
}
```

客户端只做格式校验和展示，不重排数据源给的顺序；重排由服务端/离线模型决定。这和现有 `AUGMENT-ITEMS.md` 的约定一致。

### 4.6 展示规则

- 每个英雄给 **2–3 条流派/路线**，不要只给一条“唯一答案”。
- 每条带：核心三件、鞋子、出门装、样本、选取率、lift、口径（全体/前 5%）。
- 文案用“当前数据下更高”“样本充足/偏少”，不要写“最强”“必出”。
- 明确标注 `source="stats"` / `source="rule"` / `source="hybrid"`；规则推荐继续带 `disclaimer`。
- 第 4–6 件不要伪装成“固定神装”，标成“情境位”。

---

## 5. 第二部分：实时自适应推荐

### 5.1 为什么不能直接学“状态 → 装备”

把状态定义为 `英雄 + 5 个敌人 + 4 个海克斯 + 6 件己方装备 + 经济 + 时间 + KDA`，组合数是天文数字。即使用 35.8M 场，绝大多数格也只有 0–1 局。平均样本：

| 单元 | 平均局数 | 是否可独立估计 |
|---|---:|---|
| 英雄 × 海克斯 | ~8,700 | 可以 |
| 英雄 × 海克斯 × 装备 | ~81 | 勉强，需收缩 |
| 英雄 × 前 5% × 海克斯 | ~676 | 勉强 |
| 英雄 × 前 5% × 海克斯 × 装备 | ~6 | 不行 |
| 英雄 × 敌方流派（5 类）× 装备 | ~3,800 | 可以 |
| 英雄 × 流派（6 类）× 海克斯 | ~1,450 | 可以 |

结论：**先压状态维度**。把“5 个敌人”压成 5 类威胁，把“4 个海克斯”压成标签/流派，把“6 件装备”压成已出核心数 + 关键件，才能估得动。

### 5.2 两层架构

```mermaid
flowchart TD
  S[当前状态] --> A[第一层：选流派/核心]
  S --> B[第二层：情境位重排]
  A --> A1[英雄基础流派先验]
  A --> A2[已选海克斯亲和]
  A --> A3[敌方流派适配]
  A --> A4[我方阵容/经济]
  A1 --> C[核心三件 + 鞋子 + 出门]
  A2 --> C
  A3 --> C
  A4 --> C
  B --> B1[基础单件 lift]
  B --> B2[海克斯 × 装备标签]
  B --> B3[敌方威胁 × 克制矩阵]
  B --> B4[时间/经济/格子约束]
  B1 --> D[第 4–6 件/替代件]
  B2 --> D
  B3 --> D
  B4 --> D
  C --> E[最终推荐]
  D --> E
```

**第一层：流派/核心。** 输入英雄、已选海克斯、敌方 5 人、我方阵容、分段；输出 1–2 个流派（暴击、AP 爆发、AP 消耗、on-hit、战士、坦克、辅助）及核心三件。数据来自 `build_archetypes` 和 `hero_augment_archetypes`。

**第二层：情境位。** 在核心三件之外，按当前金币、时间、敌方实际装备、KDA、已购件，给第 4–6 件和替代件排序。数据来自 `hero_enemy_items`、`hero_next_items` + 规则。

这样做的三个好处：

1. 样本量足够：流派级/敌方流派级的格子是千级，不是个位数。
2. 可解释：先说“这局走 AP 爆发”，再说“因为对面 3 个 AD，第 4 件优先护甲”。
3. 稳定：不会因为对面某件装备 OCR 抖一下就整套推荐跳变。

### 5.3 状态与威胁向量

客户端已有：英雄、敌方英雄、记分板装备/KDA、己方装备、海克斯（预留字段 `picked_augments`）、商店金币/时间。建议整理成：

```python
state = {
    "hero": "103",
    "band": "high",              # 或 all
    "augments": ["1030", "2132"],
    "owned": ["6655", "4645"],
    "gold": 1400,
    "time": 14.5,                # 分钟
    "level": 13,
    "kda": (5, 3, 9),
    "enemies": [
        {"hero": "157", "items": ["3031", "6672"], "kda": (9, 2, 4), "fed": True},
        ...
    ],
    "allies": [...],
    "confidence": 0.82,          # 识别置信度
}
```

威胁向量建议 10 维，每维 0–1：

| 维度 | 信号 |
|---|---|
| `ad_burst` | 刺客/爆发 AD、穿甲/暴击装、发育领先 |
| `ad_dps` | 射手/持续 AD、攻速/暴击装 |
| `ap_burst` | 法师/法刺、卢登/影焰/帽子 |
| `ap_poke` | 长手法师、面具/灼烧 |
| `tank_hp` | 2+ 坦克、心之钢/狂徒、高最大生命 |
| `heal` | 2+ 治疗/吸血、重伤触发 |
| `shield` | 2+ 护盾、巨蛇之牙触发 |
| `cc` | 多硬控/压制 |
| `crit_as` | 暴击/攻速、兰顿触发 |
| `true_pct` | 真实伤害/百分比生命 |

估计方式：英雄定位先验 + 实际装备类型（复用 `_items_damage_bias`）+ 海克斯标签 + KDA/发育。每维带置信度；OCR 置信度低时向先验收缩，不要硬判。

如果要把“看到敌方出了某件装备后，威胁怎么变”写成显式更新，可以用一个很轻的贝叶斯/对数几率更新：

$$
\operatorname{logit}(T_t^{\text{post}})
= \operatorname{logit}(T_t^{\text{prior}})
+ \sum_j \beta_{j,t} e_j
$$

其中 $e_j$ 是证据（敌方出了暴击装、出了振奋、KDA 领先等），$\beta_{j,t}$ 是该证据对威胁 $t$ 的权重。权重先从规则表给，之后用“威胁标签 × 装备 × 胜负”的数据校准。这样敌方新出一件装备时，只是把对应威胁从 0.4 调到 0.7，不会整套推荐瞬间翻掉。

### 5.4 打分函数

对候选装备 `i`、状态 `s`：

$$
U(i|s) = \mu_{h,b,i}
+ \lambda_a S_{a,i}
+ \lambda_e C_{i,E}
+ \lambda_t P_{i,t}
- \lambda_g G_i
- \lambda_s \text{slot}(i,s)
$$

- $\mu_{h,b,i}$：分层收缩后的单件 lift（离线表）。
- $S_{a,i}$：海克斯标签与装备标签的亲和（离线学习或人工规则）。
- $C_{i,E} = \sum_t T_t M_{i,t}$：威胁 × 克制矩阵；$M_{i,t}$ 是装备 `i` 对威胁 `t` 的克制强度（0–1，人工先验 + 数据校准）。
- $P_{i,t}$：时间/经济曲线（前期组件、后期成装）。
- $G_i$：买不起的惩罚；不要推荐 3,000 金币的成装给 1,400 金币的回合。
- `slot`：鞋子唯一、格子已满、unique passive 冲突等硬约束。

**硬约束先过滤，再打分**：

- 只在该英雄的可行池里选（`low_sample=False` 且 `pick >= 1.5%`，或核心路线内）。
- 不重复鞋子；不推荐第 7 件；不推荐已拥有/已升级等价件。
- 组件/成装按金币和格子选择；不要为了“胜率最高”推荐一个买不起的件。
- 规则命中的克制装如果不在可行池，只能作为“可选补充”，不能顶掉核心。

**路径价值**：如果当前买不起成装，用 build graph 做一步动态规划：

$$
i^* = \arg\max_{i \in \text{可购买}} \left[ U(i|s) + \max_{j \in \text{path}(i)} U(j|s) \right]
$$

也就是“先买这个小件，之后能合成那个高分大成装”。现有 `item_components()` 已经有 `into/from` 图，可以直接用。

### 5.5 海克斯怎么进模型

不要为每个海克斯手写一套六件套；用“标签 + 流派”：

1. **标签化**：从官方描述抽 `crit`、`ap`、`ad`、`on_hit`、`haste`、`tank`、`heal_shield`、`speed`、`execute`、`item`、`gold`、`revive` 等标签；人工复核 20–30 个关键海克斯。
   例如：珠光护手/双刀流/易损 → 暴击/法爆/攻速；歌利亚巨人/钢化你心 → 生命/双抗；急救用具 → 盾奶/辅助。
2. **流派分布**：`P(archetype | hero, augment)` 从数据聚合；小样本向“英雄基础流派分布 + 海克斯标签先验”收缩。
3. **流派切换**：如果海克斯与当前流派冲突（例如拿到暴击类海克斯但当前是 AP 核心），允许“换流派”，但必须满足：新流派样本 ≥ 门槛、核心装已买不超过 1 件、明确提示“这会把出装从 X 改为 Y”。
4. **微调**：不改变流派的辅助型海克斯，只调整 1–2 个情境位（例如护盾/治疗强化 → 辅助装；技能急速 → 灼烧/冷却装）。
5. **新海克斯**：没有数据时只按标签给“同类估算”，标 `basis="tag_prior"`，不参与“首选”排名。

数据优先级：

```
英雄×海克斯×装备统计（有）
  > 英雄×海克斯×流派统计（有）
  > 海克斯标签 × 装备标签（规则/学习）
  > 英雄基础出装（兜底）
```

当前只有 3081 的装备表，所以短期内大部分海克斯会落在第 2–3 层；这比“只给 3081”覆盖大得多，也不会虚构精确胜率。

### 5.6 敌方阵容怎么进模型

现有 `item_rules.py` 已经做了不少：敌方定位、实际装备伤害偏向、KDA 发育、场景触发（重伤/破盾/护甲/魔抗/打坦/抗暴）。问题是没有进入排序。建议保留这些规则作为 `C_{i,E}` 的先验，再加数据校准：

- **触发门槛**：不要看到 1 个法师就堆魔抗。至少 2 个同类型，或 1 个明显发育领先的核心（`fed` + 2 件套），才提高权重。
- **实际出装优先于英雄定位**：AP 卡莎、AD 凯南、肉卡尔玛等，继续用 `_items_damage_bias` 判断。
- **重伤**：2+ 回复/吸血，或 1 个发育领先的回复核心；前期优先 800g 小件，后期再合成大件（现有 `recommend_counter_tips` 已有这个思路）。
- **护盾**：2+ 护盾或关键盾辅；巨蛇之牙只对物理位有意义。
- **打坦**：2+ 坦克或高最大生命；百分比伤害/穿透。
- **抗暴**：敌方暴击/攻速成型后；兰顿/冰心。
- **保命**：敌方爆发/控制多，且我方无前排；金身/女妖/夜之锋刃等，按英雄可行池。

每个规则输出：`scenario_id`、触发英雄、置信度、建议装备、优先级、适用阶段。打分时乘置信度，OCR 不稳时自然降权。

### 5.7 更新循环：快 loop 和慢 loop

**快 loop（局内，毫秒级）**：

1. 触发：开商店、购买、按 Tab、海克斯三选一、每 30 秒。
2. 更新状态：金币、已购、敌方装备/KDA、时间。
3. 计算状态签名：`(hero, owned, enemy_items, augments, time_bucket, gold_bucket, kda_bucket)`。
4. 签名不变 → 用缓存；变了 → 重算。
5. 重排 top-3；加滞后：新第一名要比旧第一名高 `δ`（建议 0.15 log-odds）且连续 2 次更新才切换，避免闪烁。
6. 生成理由：列出贡献最大的 2 个特征（“敌方 3 AD”“海克斯 X 联动”“还差 400g 合成”）。

**慢 loop（离线，每天/每周）**：

1. 拉取新快照，校验 SHA-256、patch、样本时间。
2. 聚合计数，更新分层模型。
3. 导出 `build_archetypes`、`item_lift`、`hero_enemy_items`、`hero_next_items`。
4. 离线回测：时间外推、校准、top-3 命中。
5. 发布新 `seq`；客户端原子切换；保留上一版回滚。

**注意**：局内没有胜负标签，所以“在线学习”只能是状态更新，不是模型更新。真正的模型学习在慢 loop；不要宣传“AI 实时学习”。

### 5.8 模型细节

**单件/路线胜率：分层 Beta-Binomial / 逻辑回归**

- 先把原始对局聚合成 `(hero, band, augment, item/route, wins, n)` 的计数，不要拿 35M 行直接拟合。
- 似然：`wins ~ Binomial(n, p)`；`logit(p) = α + u_hero + v_band + w_item + w_item×band + w_item×augment_tag`。
- 先验：`u_hero ~ N(0, 0.3)`、`w_item ~ N(0, 0.2)`、交互 `N(0, 0.1)`；用 NumPyro/PyMC 或经验贝叶斯近似。
- 输出后验均值、5%/95% 分位；客户端只读均值和是否 `low_sample`。

**流派：潜在类别/聚类**

- 对每个英雄的核心三件 + 鞋子做 one-hot，k-means 或 latent class，`k` 用 BIC 选 3–5。
- 人工给流派命名（暴击/AP 爆发/AP 消耗/on-hit/战士/坦克/辅助）。
- 计算 `P(archetype | hero, augment)`，小样本用 Dirichlet-multinomial 收缩到英雄基础分布。

**下一件：经验转移 + 排序模型**

- 基线：`P(next_item | hero, owned_core_count, time_bucket, enemy_archetype)` 的经验计数 + 平滑。
- 数据够了再上 LightGBM ranker / 多分类，特征包括：己方核心、敌方威胁、经济、时间、海克斯标签。
- 评估 top-1/top-3 命中、NDCG；不要只看准确率，要看“推荐是否买得起/是否合法”。

**因果边界**

- 这些模型估计的是**条件相关**，不是“买了就赢”。玩家水平、局势、阵容都会混杂。
- 要证明“推荐提高胜率”，只能靠随机 A/B 或 IPS/DR；观察数据只能做校准和排序。

### 5.9 冷启动与新版本

- 新英雄/新装备：先不进主推荐，用同定位/同属性物品做内容相似度；样本够了再放。
- 新海克斯：标签先验 + “同类估算”，明确标注；不参与首选排名。
- 新版本：按 patch 隔离；不要跨 patch 池化。补丁初期样本少，向上一版收缩，并显示“样本积累中”。
- 装备 ID 变更/升级：维护等价表（现有 `_EQUIV_ITEMS` 思路），不要重复推荐。

### 5.10 评估

**离线**：

- 时间外推：用第 N 周训练，第 N+1 周测试；不要随机切分。
- 胜率模型：AUC、Brier、log loss、校准曲线。
- 下一件：top-1/top-3 命中、NDCG、买得起比例、非法推荐率。
- 路线：Spearman 排名相关、top-3 覆盖率、分段稳定性。
- 策略评估：IPS/SNIPS/DR；注意日志策略是“玩家自己买”，不是随机，倾向得分难估，结论要保守。

**在线**：

- 随机 A/B 或 switchback；主指标是胜率提升，次指标是接受率、成型时间、死亡数、伤害/承伤。
- 样本量：基线 50%，检测 +1pp 需要约 **4 万局/组**（80% power, 5% 双尾）；+2pp 约 **1 万局/组**。不要用几百局下结论。
- 先 shadow mode：只记录推荐，不展示，和实际购买/胜负对比；确认无系统性偏差再上线。

---

## 6. 实施路线

| 阶段 | 时间 | 做什么 | 交付 | 依赖 |
|---|---|---|---|---|
| P0 数据审计 | ✅ 已完成（2026-12-05） | 对比上游 `core_builds` 与掌盟 `itemcore_json`/`itemover_rec`；修 ID 映射、等价件、鞋子 | [P0_BUILD_AUDIT.md](P0_BUILD_AUDIT.md) + `scripts/p0_build_audit.py` | 无 |
| P1 总体出装 | 1–2 周 | 生成 `build_archetypes` + `item_lift`；Wilson/贝叶斯排序；2–3 条路线展示 | 新 JSON + 客户端读取 | 上游 + 掌盟 |
| P2 混合重排 | 2–3 周 | 统一打分：基础 lift + 海克斯标签 + 敌方威胁 + 经济/路径；改 `shop_recommendations` 真正重排 | 局内 top-3 + 理由 | P1、现有 `item_rules` |
| P3 条件数据 | 3–6 周 | 向上游提 5 张表；同时做 opt-in 众包；先覆盖 20 个关键海克斯 + 5 类敌方流派 | 条件表 + 回测 | 上游/众包 |
| P4 在线学习 | 6–10 周 | A/B、IPS/DR、Thompson sampling（仅近等价方案）；自动重训 | 策略评估报告 | P2/P3、流量 |

### 6.1 代码落点

| 文件 | 改什么 | 注意 |
|---|---|---|
| `lolhex/data/public.py` | 读取 `build_archetypes` / `item_lift` / `hero_enemy_items`；把新表加进 `latest.json` 校验 | 新表可选，老客户端忽略；坏行跳过，不整份失败 |
| `lolhex/build_plan.py`（新建） | 流派选择、候选过滤、打分、路径 DP、滞后 | 纯函数，便于单测；不依赖 Qt |
| `lolhex/item_rules.py` | 输出 `threat_vector`、`counter_score`、`score_delta`，不再只给文案 | 保留 `source="rule"` 和 `disclaimer` |
| `lolhex/engine.py` | `shop_recommendations()` 调用 `build_plan`；状态变化触发重算；缓存签名 | 不要每帧重算；保持现有返回字段兼容 |
| `lolhex/ui/overlay.py` | 展示 top-3、理由、置信度、“统计/规则/混合”标签 | 不改变现有浮层布局；先加字段再改视觉 |
| `tests/` | 表校验、非法推荐（重复鞋/第 7 件/买不起）、滞后、回退 | 现有 1307 条测试的基线不能破 |

**现在就能做的（不等数据）**：

1. 把 `item_rules` 的规则命中从“加标签”改成“加权进排序”，让 `next_recommended_id` 真的受敌方/海克斯影响。
2. 给 20 个关键海克斯手工打标签 + 流派倾向，先覆盖“拿到就换流派”的情况。
3. 给每个推荐加“为什么”和“样本/置信度”，把“统计/规则/混合”分开。
4. 用现有 `core_builds` 做 2–3 条路线，不要只给一条。

最小改法可以先用一个可解释的线性分（权重是拍的，必须用回测/线上数据校准）：

```python
score = (
    1.0 * (item["delta"] or 0.0)          # 相对英雄基准的胜率差，百分点
    + 0.8 * rule_hit_score(item)          # 敌方针对，0–1
    + 0.5 * augment_synergy_score(item)   # 海克斯标签亲和，0–1
    - 0.3 * unaffordable_penalty(item)    # 买不起/格子不够
)
```

先把 `next_recommended_id` 从“核心顺序第一个”改成 `argmax(score)`（核心件仍有基础分/顺序先验，只是不再无条件排第一），就能让规则真正生效；等条件表到了再替换权重。

**需要上游/商务的**：

- 5 张条件聚合表；如果 upstream 愿意，这是最快、最干净的路。
- 掌盟 101 的使用授权/法务意见；没有明确许可就只做服务端低频缓存 + 不 redistribution。
- 竞品 ARAMKit 的 benchmark/合作可能性；不建议抓取。

---

## 7. 风险与合规

| 风险 | 说明 | 缓解 |
|---|---|---|
| Riot 政策 | 禁止展示海克斯/Arena 装备胜率；Match-V5 queue 2400 403 | 不接 Riot API 做该功能；国服数据用法务确认 |
| 腾讯 ToS | 101 是未公开协议，可能限流/变更/禁止抓取 | 服务端缓存、限频、署名、先问授权；准备 fallback |
| 项目红线 | SGP、LCU 写操作/未授权路径、2999、内存、注入 | 不碰；只截屏 + 白名单只读 + 聚合数据 |
| 统计混杂 | 装备胜率受玩家水平/局势影响 | 分层、收缩、lift、A/B；文案写“相关” |
| 小样本 | 前 5% × 海克斯 × 装备只有个位数 | 部分池化、流派压缩、门槛抑制 |
| OCR 抖动 | 敌方装备/海克斯识别不稳 | 置信度加权、滞后、回退先验 |
| 版本漂移 | 补丁改变装备/海克斯 | 按 patch 隔离、快速刷新、显示样本时间 |
| 推荐过载 | 一次给太多件，玩家反感 | top-3 + 理由 + 备选；不“替玩家做决定” |

Riot 政策里还有两条对产品设计有直接影响：

- “Products may not provide any game-session-specific information that would be previously unknown to the player.” 我们只基于玩家可见的记分板/商店，不读隐藏信息，没问题。
- “Apps that dictate player decisions.” 不要只给一个“必须出”的结论；给 2–3 个选项和理由，让玩家决定。

---

## 8. 需要你决定的事

1. **掌盟 101 能不能用？** 建议：服务端低频缓存、先法务确认、只做派生聚合、不做客户端直连；没有许可就退回纯上游。
2. **要不要向 upstream 提条件表？** 建议：要，按 3.5 的 5 张表，先 20 个海克斯 + 5 类敌方流派，别一次铺全。
3. **众包做到什么程度？** 建议：opt-in、默认关闭、只上传脱敏聚合；先用于验证，不用于初始先验。
4. **分段策略？** 建议：全体 + 前 5% 两档展示；前 5% 样本不够就标“全体”，不要静默混用。
5. **是否接受规则推荐？** 建议：接受，但必须 `source="rule"` + `disclaimer`；短期规则是主力，长期用数据替换。

---

## 9. 本次调研总结（2026-12-05）

### 9.1 数据源结论

- **总体出装基线**：上游 [`aramhex-data`](https://github.com/czgreat/aramhex-data)（35.8M 场）已经够用；掌盟 101 只补全六件、鞋子、出门装和交叉校验，不替代上游胜率。
- **实时条件出装**：公开聚合数据不够，需要 `英雄×海克斯×装备`、`英雄×敌方流派×装备`、`状态→下一件` 三类条件表；优先让上游聚合，其次 opt-in 众包。
- **Riot 官方 API**：`queue 2400` 的 Match-V5 返回 403/空，且 Riot 政策禁止展示海克斯/Arena 装备胜率；不能作为本功能的数据源。
- **SGP / LCU token**：SGP 能取 queue 2400，但违反项目第 16 条；不碰。
- **LCU 只读**：当前 4 条白名单能拿账号、选人 session、对局列表，但拿不到单局装备/海克斯/购买顺序。扩到 `games/{gameId}` 或 timeline 可能多拿一些“自己的对局详情”，但仍只是个人/队友的有限样本，不能替代全服统计，且需要改 `AGENTS.md`、做隐私和法务确认；**不建议为推荐系统主数据去扩 LCU**。

### 9.2 P0 审计结果

| 项目 | 结果 |
|---|---|
| 比对英雄 | 173 / 173，失败 0 |
| 未知装备/鞋子/出门装 ID | 0 / 0 / 0 |
| 首选三件套顺序完全一致 | 41（23.7%） |
| 装备集合一致（含顺序一致） | 56（32.4%） |
| 上游首选在掌盟前三 | 79（45.7%） |
| 掌盟首选在上游前三 | 99（57.2%） |
| 首选路线平均 Jaccard | 0.562 |
| 实际别名 | `2530→2526`（11 个英雄）、`3121→3119`（9 个英雄） |
| `core[0]` 非 Wilson 最优 | 9 个英雄；其中 4 个是不同装备集合 |

9 个排序异常里，4 个是不同装备集合：艾希、特朗德尔、厄加特、克烈；5 个只是顺序不同：布隆、沃里克、俄洛伊、佛耶戈、瑟庄妮。最典型的是艾希：`core[0]` 为 42.33% 胜率 / 24,055 局，Wilson 最优为 47.23% / 4,207 局。

**结论：ID 层干净，但口径和排序层有坑。** 上游和掌盟不能直接混表；`core_builds[0]` 不能无条件当第一推荐。详见 [`P0_BUILD_AUDIT.md`](P0_BUILD_AUDIT.md)。

### 9.3 后续工作

| 优先级 | 工作 | 产出 |
|---|---|---|
| P1-1 | 修 `core_builds[0]` 排序：按 Wilson 重排或让上游修 | 9 个异常英雄的处理结论；客户端不再盲信 `core[0]` |
| P1-2 | 别名表集中到数据层 | `2526/2530`、`3119/3121`、模式专属 ID 不再多处维护 |
| P1-3 | 验证掌盟 `itemcore` 的顺序语义 | 明确能否当三件套购买顺序用 |
| P1-4 | 生成 `build_archetypes` + `item_lift` 第一版 | 每英雄 2–3 条流派、核心三件、鞋子、出门装、样本/lift |
| P1-5 | 用现有数据做混合重排 | 规则真正影响 `next_recommended_id`，不再只加提示 |
| P2 | 海克斯标签/流派 pivot + 敌方威胁/克制矩阵 | 拿到关键海克斯/敌方阵容时改变推荐 |
| P3 | 向上游提 5 张条件表；分层模型 + 回测 | 条件出装统计 |
| P4 | shadow mode、A/B、IPS/DR | 胜率提升与接受率验证 |
| 并行 | 掌盟 101 授权/法务确认；不重新分发原始响应 | 使用边界 |

**一句话**：上游做基线，掌盟做补充，P0 已证明 ID 干净但排序/口径有坑；下一步先修 `core[0]`，再用现有数据做混合重排，最后才补条件表。

---

## 附录 A：关键公式

**Wilson 下界**：

$$
\text{LCB} =
\frac{\hat p + \frac{z^2}{2n} - z\sqrt{\frac{\hat p(1-\hat p)}{n} + \frac{z^2}{4n^2}}}
{1 + \frac{z^2}{n}}
$$

**贝叶斯收缩**：

$$
\tilde p = \frac{w + k p_0}{n + k}
$$

**分层模型（简化）**：

$$
\operatorname{logit}(p_{h,b,i}) = \mu + u_h + v_b + w_i + (w_i \times b) + (w_i \times \text{tag}(a)) + \varepsilon
$$

**威胁 × 克制**：

$$
C_{i,E} = \sum_t T_t M_{i,t}
$$

**策略价值（IPS）**：

$$
\hat V(\pi) = \frac{1}{n}\sum_{j=1}^{n} \frac{\pi(a_j|x_j)}{\mu(a_j|x_j)} r_j
$$

**样本量（两组比例，近似）**：

$$
n \approx \frac{2(z_{1-\alpha/2}+z_{1-\beta})^2 p(1-p)}{\Delta^2}
$$

---

## 附录 B：客户端打分伪代码

```python
def recommend(state, model):
    # 1) 硬约束
    pool = [i for i in model.hero_pool[state.hero] if legal(i, state)]

    # 2) 第一层：流派
    archetypes = score_archetypes(state, model)  # prior + augment + enemy + ally
    arch = archetypes[0]

    # 3) 第二层：情境位
    scored = []
    for item in pool:
        u = model.item_lift[state.hero].get(item, 0.0)
        u += model.augment_item_score(state.augments, item)
        u += model.counter_score(state.threats, item)
        u += model.tempo_score(state.time, state.gold, item)
        u -= model.slot_penalty(item, state.owned)
        if not affordable(item, state.gold):
            u += model.path_value(item, state)  # 先买组件
        scored.append((u, item))

    scored.sort(reverse=True)
    top = [i for _, i in scored[:3]]

    # 4) 滞后：避免闪烁
    if state.prev_top and top[0] != state.prev_top[0]:
        if scored[0][0] - state.prev_top[1] < 0.15:
            top = [state.prev_top[0]] + [i for i in top if i != state.prev_top[0]][:2]

    # 5) 理由
    return [with_reasons(i, state, model) for i in top]
```

---

## 附录 C：参考

- [aramhex-data](https://github.com/czgreat/aramhex-data)：35.8M 场统计、口径、CC BY-NC 4.0。
- [Riot queues.json](https://static.developer.riotgames.com/docs/lol/queues.json)：queue 2400 = ARAM: Mayhem。
- [Riot Developer Portal - Game Policy](https://developer.riotgames.com/docs/lol#game-policy)：禁止展示海克斯/Arena 装备胜率。
- [Riot developer-relations #1154](https://github.com/RiotGames/developer-relations/issues/1154)：Mayhem 对局数据不公开的背景。
- [Amberstone SGP client](https://github.com/Remus3/Amberstone/blob/main/core/sgp_client.py)：Match-V5 对 queue 2400 返回 403，SGP 可取。
- [leagueakari QQ101 审计](https://github.com/leagueakari/leagueakari/blob/5dcd424ffe36a513fb549fcc15affdbe38b0bcd0/docs/qq101-data-audit-2026-09-27.md)：掌盟 101 接口、字段、单位、坑。
- [leagueakari OP.GG 审计](https://github.com/leagueakari/leagueakari/blob/5dcd424ffe36a513fb549fcc15affdbe38b0bcd0/docs/champion-data/opgg-audit-2026-11-15.md)：OP.GG Mayhem 元数据。
- [ARAMKit](https://aramkit.com/en-US)：45.4M 场、高分段、Win lift、核心装/海克斯分阶段，竞品基准。
- [ARAMMayhem Data](https://arammayhem.com/data/)：CC BY 4.0 选取率数据，明确不含胜率。
- [HT4Rec: Hierarchical Transformers for Group-Aware Sequential Recommendation](https://dl.acm.org/doi/fullHtml/10.1145/3511047.3537667)：MOBA 购买序列推荐。
- [Context-aware item recommendation (fuzzy logic thesis)](https://davinci.fmph.uniba.sk/~barancik5/Diplomova_praca.pdf)：局内动态装备推荐。
- [Off-Policy Evaluation and Learning in Contextual Combinatorial Bandits](https://dl.acm.org/doi/pdf/10.1145/3640457.3688099)：组合推荐/离线评估。
