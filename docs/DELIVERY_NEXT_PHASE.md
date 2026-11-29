# 海斗帮手下一阶段交付说明

> 交付日期：2026-11-29
> 适用分支：`feat/apple-ui-contract-preview`
> 交付类型：评审结论、实施顺序与验收约束
> 关联文档：[`AGENTS.md`](../AGENTS.md)、[`HANDOFF_V2.md`](HANDOFF_V2.md)、[`API_CONTRACT.md`](API_CONTRACT.md)、[`ROADMAP.md`](ROADMAP.md)

## 1. 本次交付结论

当前 UI 与功能路线的判断总体成立，建议继续沿用“Apple/Linear 的弱边界桌面骨架 + 少量海克斯状态色”的方向。当前最需要处理的是信息层级、页面空间分配和商店首帧响应，而不是先堆叠阴影、渐变或毛玻璃。

本次交付只新增文档，不改变运行时代码。文档的目标是为下一位开发者提供一份可执行的工作顺序，并明确哪些功能已经存在、哪些功能仍需实测或实现。

## 2. 当前真实状态

### 已完成

- PySide6 主窗口已具备浅色/深色主题、组件化卡片、英雄排行、详情返回、队友 ID 卡和敌方规则卡。
- `ShopLayer` 已支持商店装备框选、已购状态、下一件推荐、统计推荐与规则推荐的不同状态色。
- `ItemIconBank`、`classify_batch()`、商店顶栏门控、动态网格定位和 `ShopViewCache` 已落地。
- 选人队友 OCR 已包含放大、对比度处理和多帧投票；`rescan_teammates()` 已接入引擎状态。
- `item_rules.py` 已支持基于敌方英雄定位的初版规则推荐。
- 规则推荐必须携带：

  ```python
  {
      "source": "rule",
      "disclaimer": "规则推荐 · 非统计结论",
  }
  ```

### 尚未完成或尚未验证

- PySide6 仍保留 `workspaceCard` 与多层同级卡片边框，尚未完全迁移到 preview 中“空间与字阶优先、减少嵌套边框”的目标。
- 导航图标、滑动胶囊、真正的 Segmented Control、Toggle Switch 和 Spotlight 命令面板仍需完善或实现。
- 英雄锚点区仍是主窗口共享区域，在排行页和设置页占用过多垂直空间。
- 商店已完成识别链路，但后台预热、关店态轻量门控、端到端首帧延迟测量和阶段化出装状态机仍需补齐。
- `scoreboard.py`、记分板装备/KDA 识别和动态威胁规则引擎尚未完成，必须先取得真实 Tab 截图校准 ROI。
- 队友名片的外部战绩查询仍应保持可选、显式配置和不上传 ID 的默认行为。
- 布隆图标终稿、独立安装包 AppId 和正式发版流程仍属于后续收尾工作。

## 3. 推荐实施顺序

### 第 0 步：重新确认测试基线

在任何 UI 改动前执行：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q
```

`HANDOFF_V2.md` 记录的最新基线是 `1280 passed, 18 skipped`；`AGENTS.md` 中仍保留旧的 `1254 passed, 24 skipped`。本次交付环境曾出现 `.venv/bin/python` 不存在，因此上述数字尚未在本次交付中重新验证。后续必须以实际命令输出为准，并同步修正文档中的旧数字。

### 第 1 步：完成主窗口视觉骨架

涉及文件：`lolhex/ui/theme.py`、`lolhex/ui/mainwindow.py`、`lolhex/ui/cards.py`。

1. 统一 `API_CONTRACT.md`、`preview/index.html` 和 `theme.py` 的 Token，避免颜色和层级定义各自漂移。
2. 先移除或弱化 `workspaceCard` 外层业务边框，减少同级子项的连续描边。
3. 子项优先使用留白、背景色阶和少量 hairline 分隔；阴影只用于少数顶层浮起区域。
4. 英雄氛围区只在“出装与加点”详情页展开；排行页和设置页使用紧凑英雄胶囊，或隐藏该区域。
5. 增加可复用的 Segmented Control、Toggle Switch 和轻量指标组件。
6. 导航按钮增加图标和滑动胶囊，但保留现有 `_nav_buttons[i]` 与 stack 索引的兼容关系。

验收重点：视觉层级改善后，现有页面操作、主题切换和浮窗像素隔离不变。

### 第 2 步：降低商店首帧延迟并引入阶段化提示

涉及文件：`lolhex/engine.py`、`lolhex/vision/shop.py`、`lolhex/ui/overlay.py`、商店相关测试。

1. 在进入对局后后台预热 `ItemIconBank`，确保首次开店不在识别线程同步构建图标库。
2. 关店态只运行商店顶栏轻量门控；检测到打开后立即进入扫描并通知 `ShopLayer` 重绘。
3. 记录端到端耗时：按下 `P`、检测到开店、完成网格定位、完成装备识别、显示首帧。
4. 依据底部 6 格已购装备推进状态：出门装、首件核心、合成小件、第二/第三件核心和规则抗性装。
5. 清楚区分统计顺位与规则推荐。第四件以后没有严格购买顺序数据时，使用“常出后续”或“推荐合成件”等准确表述。
6. 取得真实商店“推荐”页截图后，再补齐推荐页三张大卡的定位和框选。

验收目标：以真实机器上的 p50/p95 端到端数据为准，不把 `classify_batch()` 的局部耗时直接当成用户首帧延迟。

### 第 3 步：实现 Tab 记分板与动态威胁

涉及文件：新建 `lolhex/vision/scoreboard.py`，并扩展 `lolhex/engine.py`、`lolhex/item_rules.py`、`lolhex/ui/overlay.py` 和测试。

前置素材：

- 一张中后期、按住 `Tab` 的全屏原始截图，包含双方头像、装备和 KDA。
- 一张商店“推荐”页全屏原始截图。

实现顺序：

1. 先做记分板门控和 10 人头像 ROI 定位。
2. 再做装备格批量识别，并为每个格保存 `item_id`、相似度和未确认状态。
3. 最后做敌方 KDA 单行 OCR，允许识别失败并保留上一帧已确认结果。
4. 将结果写入 `Engine.state["scoreboard"]` 和 `Engine.state["enemies"]`，来源标记为 `scoreboard_ocr`。
5. 在规则引擎中融合静态定位、真实装备属性和 KDA 威胁；规则建议仍必须保留规则声明。
6. 将“实际伤害构成”和“定位规则画像”分开表达。当前 `enemy_profile()` 的 AP、AD、坦克、辅助标签可能重叠，不能直接当成互斥伤害比例堆叠条。

验收重点：每个字段带置信度或未确认状态；中途启动、Tab 短暂出现、局部 OCR 失败都不能清空已有可信数据。

### 第 4 步：队友名片与外部查询协议

涉及文件：`lolhex/vision/teammates.py`、`lolhex/ui/mainwindow.py`、`lolhex/ui/overlay.py`、配置和数据协议文档。

先完成客户端侧能力：

- 每个队友独立名片；
- 单人复制和全队复制；
- 识别置信度与手动修正；
- 一键打开外部战绩网页；
- 可选外部 API 摘要协议。

外部查询默认关闭，不上传队友 ID；国服数据源和 NAS 聚合服务在数据来源明确前不实现。该功能不得与 UI 视觉重构强绑定。

### 第 5 步：品牌和发布收尾

- 按既定原皮设定重绘布隆竖大拇指图标。
- 重新生成 `lolhex/ui/icon.png` 与多尺寸 `packaging/lolhex.ico`。
- 正式发版前修改独立安装包 AppId，并恢复正式发布流程。
- 测试包使用新的 `test.9` 标签，禁止复用 `test.1` 至 `test.8`。

## 4. 工程硬约束

以下约束在实施过程中不能改变：

- 不连接 LCU，不走 2999 端口，不读内存，不注入，不模拟按键或鼠标；只截屏识别与显示。
- 规则推荐与统计推荐严格分层；规则结果必须带 `source="rule"` 和 `disclaimer="规则推荐 · 非统计结论"`。
- `MainWindow.tabs` 索引保持：`0=出装与加点`、`1=海克斯选择`、`2=设置`、`3=英雄排行`。
- `self._nav_buttons[i]` 必须继续对应 stack 索引 `i`。
- `ControlPanel.PANEL_BG["standard"]` 保持 `#101318ee`。
- 主窗口 `QLabel` 不得出现包含“底色”或“背景”的文案。
- 主窗口 QSS 不得污染 overlay；`test_overlay_is_pixel_identical` 必须继续通过。
- `IconCache` 默认离线；新图标优先内置在 JSON 并纳入打包数据。
- 保留 `海克斯大乱斗统计数据（github.com/czgreat/aramhex-data），CC BY-NC 4.0` 署名。
- 不把凭据写入仓库，不增加广告或商用功能。

## 5. 交付验收清单

### 文档与代码状态

- [ ] 重新运行全量测试并记录真实通过/跳过数量。
- [ ] 补充真实 Tab 截图和商店“推荐”页截图，完成 ROI 校准。
- [ ] UI 改动后检查 tab 索引、导航按钮索引、overlay 像素隔离和 QLabel 文案约束。
- [ ] 商店改动后记录端到端首帧 p50/p95。
- [ ] 动态威胁结果检查规则声明、来源字段、置信度和未确认状态。
- [ ] 变更完成后只在功能分支提交，再按仓库规则使用 `git push origin <branch>` 双推。

### 本次提交范围

本次提交只包含本交付文档及其索引更新，不包含 UI、识别或规则代码改动。后续实现应按本文件的阶段拆分为小批次提交，便于测试和回滚。
