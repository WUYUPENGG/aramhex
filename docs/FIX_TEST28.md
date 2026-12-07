# `test.28` 修复与优化记录（小地图等宽对齐 + 独立关店看门狗 + OCR 预热 + 低配省电模式）

- **日期**：2026-12-07
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`test.27`（提交 `29f3b30`）→ **目标标签**：`test.28`（`1.3.0-test.28`）
- **用户实机反馈与需求**：
  1. 现有浮窗/识别框在 4K 屏下变宽，希望**对局内浮窗默认按 100% 小地图比例对齐右下角小地图宽度**，首次入局自动检测游戏小地图实际缩放比例并持久化沿用；
  2. 前期 OCR 初始识别耗时过长，过一段时间变快；
  3. 前期商店关闭后仍有拖影，过一段时间后变得很丝滑；
  4. 新增「低配省电模式」开关，方便低配/老旧电脑用户在不掉帧的前提下使用。

---

## 一、本轮改动详情

### 1. 浮窗宽度对齐右下角小地图 + 首次入局自动检测持久化
- **新增文件**：`lolhex/vision/minimap.py`（纯 OpenCV `<1ms` 检测右下角正方形小地图古铜/金属外框，实机 3 张 4K 截图 `Screen11.png`/`Screen12.png`/`海克斯.png` 全部一致命中 `ratio=0.2569 / 555px`）。
- **配置与持久化**：
  - `lolhex/config.py` 新增 `minimap_width_ratio: float = 0.0`（`0.0` 表示使用默认 100% 比例 `0.255`；首次入局连续 2 帧一致后自动落盘持久化，后续对局一直沿用）。
  - `lolhex/engine.py` `_aux_ingame_tick` + `_observe_minimap_scale` 在首次进入真实局内（非加载页、未开店）时自动检测并保存。
- **浮窗适配与防双重放大**：
  - `lolhex/ui/overlay.py` `ControlPanel._sync_resolution_scale(rect, in_client=...)`：
    - **对局内（`in_client=False`）**：按 `round((h * eff_ratio / dpr) * user_scale)` 计算 Qt 逻辑宽度，除以 Windows 真实 DPI 缩放倍率 `dpr`，彻底消除 4K 150%/200% 下的双重放大；同步收紧 `opacity_slider` 与 `btn_skip_item` 宽度使按钮栏在 275px 宽度下完整展示；
    - **选人客户端（`in_client=True`）**：无小地图，保持 `360px` 经典宽度以完整展示队友战绩名片。
  - `lolhex/recommend.py` 将海克斯跨卡位提示缩短为 `改刷「{alt_name[:5]}」`，避免拉宽三选一标签框。

### 2. 独立 25ms 商店关店看门狗 + 空背包跳过 5 档暴力缩放搜索（根治前期关店拖影）
- **根因**：前期开局背包为空且 `hud_scale_locked=False` 时，`read_inventory()` 每帧暴力枚举 5 档 HUD 缩放（30 次模板匹配），加之页面缓存未热，单次 `scan_shop()` 耗时 150–250ms，在单线程里阻塞了 30ms 关店探针。
- **具体改动**：
  - `lolhex/engine.py` 新增独立极轻量线程 `_shop_close_watchdog`（仅在 `shop_open == True` 时以 25ms 周期做 `<0.4ms` 顶栏微裁剪与指纹比对，完全不被 `scan_shop()` 阻塞；关店时立刻清状态并直推 Qt 隐藏，过期帧由 `publish_guard` 丢弃）。
  - `lolhex/vision/shop.py` 新增 `_inventory_slots_look_empty()` 与 `skip_scale_search` 参数：当 2999 实时接口已确认 0 件装备，或默认 6 格全为均匀暗底空槽时，直接跳过其余 4 档缩放搜索。

### 3. 后台低优先级 OCR 预热 + 低配省电模式开关
- `lolhex/engine.py` 新增 `_prewarm_ocr()`：启动 1 秒后以最低线程优先级（`lowest` + EcoQoS）在后台静默加载 `OCR.get()` 并跑完 `64×32` 首帧 ONNX 编译，消除首次海克斯 1.5–4 秒冷启动（低配省电模式下自动跳过，保持启动零负担）。
- `lolhex/config.py` 新增 `low_power_mode: bool = False`，开启后 `speed_factor` 自动 ×2、商店全屏重扫间隔放宽至 `0.45s`（关店看门狗仍保持 `45ms` 快速防残影）。
- `lolhex/ui/mainwindow.py` 设置页新增勾选框「低配省电模式（降低后台扫描频率，保护老电脑帧数）」。

---

## 二、验收与不变量检查

- **实机验证**：在 3 张真实 4K 大乱斗截图（`Screen11.png`、`Screen12.png`、`海克斯.png`）上验证 `detect_minimap_ratio()`，3 张全部精准一致命中 `0.2569`（`555px`）。
- **新增单测**：`tests/test_test28_minimap_watchdog_lowpower.py`（5 项：小地图比例检测与持久化、4K 150% DPI 浮窗对齐、独立关店看门狗、空背包跳过 5 档暴力搜索、低配模式配置与 `speed_factor`）。
- **全量回归**：`1358 passed, 18 skipped`（0 失败；含 `test_overlay_focus.py`、`test_theme.py`、`test_p0_recognition_protocol.py`、`test_test15_fixes.py`、`test_test27_shop_and_reroll.py`）。
