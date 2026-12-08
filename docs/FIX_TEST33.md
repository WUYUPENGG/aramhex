# test.33 修复与视觉升级记录（LoL 主题选取框预设 · 默认「棱彩圣殿」）

## 1. 元信息
- **日期**：2026-12-09
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本 / 目标标签**：基线 `test.32`（`f88f4b5`）→ 目标 **`test.33`**（版本号 `1.3.0-test.33`）
- **需求来源**：用户反馈商店装备选取框与海克斯三选一 OCR 标注框单线条偏单调，希望提供更贴合《英雄联盟》主题且特效细致的预设，并在 4 套动态视觉对比页中选定 **预设 C · 棱彩圣殿（Prismatic Arena）**。

---

## 2. 逐项改动记录

### 2.1 新增 PySide6 矢量选取框渲染模块（[lolhex/ui/frame_styles.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/frame_styles.py)）
- **内置 5 套风格预设（默认 `prismatic` 棱彩圣殿）**：
  1. **`prismatic`（棱彩圣殿 · 默认）**：
     - **商店装备框**：外围柔和光晕 + 贴边斜切语义主框（严格锚定绿色首件 / 紫色海克斯联动 / 琥珀针对装，避免 0.2s 扫视串色）+ 四角悬浮能量爪（留 2px 呼吸缝隙，承载旋转虹彩流光与微幅呼吸伸缩）+ 沿外边框环绕游走的棱彩星光（绝不穿过装备图标中心）。
     - **商店底部铭牌**：胶囊渐变磨砂铭牌 + 棱彩微光描边。
     - **海克斯三选一框**：深海磨砂底板 + 顶部镜面高光线 + 稳固金青语义边框；**首选卡**额外叠加斜向玻璃扫光（Sheen Sweep）、外围柔光脉冲与四角悬浮虹彩能量爪。
  2. **`hextech`（海克斯精工）**：暗金八角切角双层框 + 四角黄铜护角 + 顶心海克斯棱钻 + 沿边鎏金流光；海克斯首选展开对称双翼金冠。
  3. **`freljord`（极地霜刻）**：嚎哭深渊冰棱尖刺护角 + 极光流动 + 星芒冰晶闪点；海克斯首选带三棱冰冠与左右冰刃翼纹。
  4. **`tactical`（战术战徽）**：源计划断边重甲准星（画面遮挡最小）+ 脉冲锁定微缩；海克斯卡带左侧 4 段胜率能量条与扫描线。
  5. **`classic`（极简经典）**：保留原版单线圆角磨砂卡片供习惯极简风格的玩家切换。
- **识别零干扰红线**：商店框选严格不填充图标中心区域，沿边星光与悬浮爪全部落在外缘；`drawn` 遮罩继续只登记四条边框与底部标签，保证 `ItemIconBank` 图标模板匹配 100% 稳定。

### 2.2 浮层轻量 30fps 动效与低配省电自动降级（[lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)）
- `ShopLayer` 与 `BadgeLayer` 均接入 `QTimer(33ms)`（~30fps 轻量矢量重绘）：
  - **按需激活**：仅在窗口可见、非 `low_power_mode`、非 `classic` 风格且存在主推装备/首选海克斯时启动；窗口隐藏（`hideEvent`）、关闭商店、切到 `classic` 或开启「低配省电模式」时立即停止定时器（退化为静态精雕边框，0 持续重绘 CPU 占用）。
  - **局部脏区重绘**：`BadgeLayer._on_anim_tick()` 仅标记首选卡所在 `QRegion`（外扩 10px 防止悬浮爪被裁切），其余两张卡零重绘。
  - **顶栏分类指引同步升级**：`ShopLayer` 的 `nav_hint` 目标分类高亮框同步复用当前主题风格。

### 2.3 配置持久化与设置页入口（[lolhex/config.py](file:///Users/wuyupeng/project/aramhex/lolhex/config.py)、[lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)、[lolhex/ui/mainwindow.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/mainwindow.py)）
- `Settings` 新增 `frame_style: str = "prismatic"`，并在 `Settings.load()` 做白名单校验（非法值回退 `"prismatic"`）。
- `Engine.snapshot()["settings"]` 透传 `frame_style` 与 `low_power_mode`，确保设置切换即时反映到局内浮层。
- 主窗口设置页在「外观模式」下方新增 **「选取框风格」** 下拉框，修改即生效并持久化至 `config.json`。

---

## 3. 遗留与后续规划
- 本轮已将 4 套 LoL 预设与极简经典全部内置到设置页并默认启用「棱彩圣殿」；后续若需进一步自定义颜色强度或动效速率，可在 `frame_styles.py` 中扩展细粒度参数，不阻塞本轮发包。

---

## 4. 验收与不变量检查
- **新增专项回归测试**：[tests/test_test33_frame_styles.py](file:///Users/wuyupeng/project/aramhex/tests/test_test33_frame_styles.py)（23 个参数化用例，已加入 [scripts/run_regression.py](file:///Users/wuyupeng/project/aramhex/scripts/run_regression.py) Gate 4），覆盖：
  - `frame_style` 默认值、持久化与非法值回退；
  - 5 套预设绘制商店框时装备图标中心像素 100% 透明（零 OCR 遮挡）+ 外围边框与标签有正常像素输出；
  - 5 套预设 × 3 种海克斯结论（`best`/`ok`/`reroll`）无报错渲染；
  - `ShopLayer` / `BadgeLayer` 动效定时器在可见/低配省电/`classic`/隐藏时的严格启停；
  - 主窗口设置页下拉默认 `prismatic` 及切换持久化。
- **5 道门禁全量回归**：执行 `.venv/bin/python scripts/run_regression.py` 退出码 `0`：
  - Gate 1：`66 passed`（4.5s）
  - Gate 2：`78 passed`（12.2s）
  - Gate 3：`4 passed`（1.5s）
  - Gate 4：`140 passed`（7.6s）
  - Gate 5：**`1390 passed, 18 skipped`**（0 失败）
- **合规与 UI 契约**：未新增任何游戏客户端写操作、内存读取或按键钩子，纯 PySide6 透明层矢量绘制；已通过 Gate 3 只读边界静态审计与 Gate 4 UI 几何契约。
