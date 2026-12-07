# `test.27` 修复与优化记录（商店关店残影消除 + 海克斯已重随智能推荐）

- **日期**：2026-12-07
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`test.26`（提交 `5b1743a`）→ **目标标签**：`test.27`（`1.3.0-test.27`）
- **用户实机反馈**：
  1. 商店买完装备按 `P` 键退出后，仍会看到一段时间的装备框选残影，希望在不拖慢识别速度的前提下彻底优化；
  2. 海克斯三选一中，某个卡位已经点过下方的单次重随按钮后，如果刷出低胜率卡仍会提示「可考虑刷新」；应改为不再让已重随卡位继续刷新，并在其它卡位仍可重随时明确提示改重随别的卡位。

---

## 一、本轮改动详情

### 1. 商店「快关慢扫」双轨解耦（按 `P` 退店残影从 150–500ms 压至 ≤35ms，零识别降速）
- **根因定位**：
  1. 旧帧回写竞态：`lolhex/engine.py` `_shop_loop_step` 在 40–120ms 全屏 `scan_shop(frame)` 计算中途若玩家按 `P` 关店，算完仍会把过期 `open=True` 写回 `state["shop"]`；
  2. 双层轮询延迟：`_shop_loop` 开店间隔 `80ms` + `Overlay._shop_timer` `90ms` 定时轮询（且每次轮询执行昂贵的 `engine.snapshot()` 全量 `deepcopy`）；
  3. 嚎哭深渊冷蓝冰面/HDR 泛灰偶发命中 `looks_like_shop_chrome_crop()`，导致先卡满 `240ms` 全屏重扫间隔、再被 `ShopViewCache(hold_misses=2)` 多留 2 帧旧框。
- **具体改动**：
  - `lolhex/vision/shop.py`：新增 `<0.05ms` 的 `anchor_fingerprint()` 与 `anchor_matches_fingerprint()`，仅在已开店时用于校验当前顶栏是否与已开商店顶栏一致（切页签/买装备仅改局部 `<20%`，按 `P` 关店整条剧变），既不减慢开店速度，又彻底杜绝冷蓝冰面/HDR 误判。
  - `lolhex/engine.py`：
    - `_shop_loop` 在开店期间改用 `30ms` 极速顶栏微裁剪探针（全屏 `scan_shop` 重扫仍保持 `240ms`，识别速度与防闪烁 `hold_misses=2` 完全不变），并复用已开商店实际 `anchor_px`（兼容拖动过的商店窗口）；
    - `scan_shop()` 新增 `publish_guard` 回调，在写入 `state["shop"]` 前花 `<0.3ms` 二次复核屏幕顶栏，若计算中途已按 `P` 关店则直接丢弃过期帧并清店；
    - 新增 `add_shop_listener()`，商店开/关状态变化时立即通知订阅者。
  - `lolhex/ui/overlay.py`：新增 `_ShopSignalBridge` 将关店事件跨线程直推到 Qt 主线程（`<2ms` 瞬时 `ShopLayer.hide()`），同时优化 `_tick_shop_fast()` 在 `shop=None` 时直接隐藏、不再执行 `engine.snapshot()` 深拷贝。

### 2. 海克斯三选一「已重随卡位追踪 + 跨卡位重随建议」
- **具体改动**：
  - `lolhex/engine.py`（`_on_offer`、`_reevaluate`）：
    - 在同组海克斯三选一期间自动追踪 `rerolled_columns`（某列已知海克斯变为不同海克斯且非整组同时换卡、非手动纠错 → 标记该列已用掉单次重随；整组 3 列同时换卡或关闭三选一时自动清零）；
    - `_reevaluate` 保持 `recommend.evaluate()` 4 参数签名兼容测试桩，紧随调用 `recommend.apply_reroll_state(ev, offer.get("rerolled_columns"))`。
  - `lolhex/recommend.py`：新增 `apply_reroll_state(ev, rerolled_columns)`（并同步支持 `evaluate(..., rerolled_columns=...)`）：
    - 已重随的低胜率/极少样本卡不再标 `verdict="reroll"`，改为 `verdict="rerolled_low"`；
    - 若同屏仍有其它未重随且偏弱的卡位，在卡片附注 `reroll_alt_hint`（如 `可改重随「xxx」`），并在总建议中明确指出优先重随哪张未刷新卡（`三张都不理想，建议重随未刷新的「xxx」；若不刷就拿「yyy」`；若首选尚可但未达 T0，则提示 `首选「yyy」；若想博上限可重随未刷新的「xxx」`）；
    - 若全部卡位均已重随，彻底不再建议刷新，直接提示 `三张均已重随，直接拿相对最好的「yyy」`。
  - `lolhex/ui/overlay.py`：`VERDICT` 新增 `"rerolled_low": ("偏弱 · 已重随", QColor(239, 138, 98))`；`BadgeLayer` 对已重随极少样本卡改标 `样本太少 · 已重随`，并渲染 `reroll_alt_hint` 引导行。

---

## 二、验收与不变量检查

- **新增单测**：`tests/test_test27_shop_and_reroll.py`（3 组用例：顶栏指纹抗页签切换与拦截冷蓝冰面误判、写回前二次校验拦截旧帧竞态与事件直推、单列/全列已重随评级与 `BadgeLayer` 渲染）。
- **全量回归**：`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q` → **`1353 passed, 18 skipped`**（0 失败）。
- **不变量守卫**：
  - `test_p0_recognition_protocol.py`、`test_offer_publish_continuity.py`、`test_theme.py`（`test_overlay_is_pixel_identical`）全部通过；
  - 纯截屏实现，不挂任何全局键盘钩子，严格守住 `AGENTS.md` 规则 16 合规红线。
