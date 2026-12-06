# `test.21` 修复与交接记录

- **日期**：2026-12-06
- **分支**：`feat/apple-ui-contract-preview`
- **基线版本**：`13927a7`（`test.20`）→ **目标标签**：`test.21`（已核对 `git tag -l "test.*"`，未复用历史标签）

---

## 一、本轮修复清单

### 1. 桌面端 / 局内浮窗 / 商店打框核心三件统一为单一真源（修复贝尔维斯破败 vs 荒野箭割裂）
- **现象**：贝尔维斯（`200`）在浮窗显示首件为破败王者之刃（`3153`，51.9%），而商店实际打框推荐育恩塔尔荒野箭（`3032`，61.2%）。
- **根因**：`lolhex/panel.py` 此前默认走 `hero_bundled.json` 的 `builds.core`，而 `lolhex/data/public.py` 的 `shop_item_stats()` 走 `core_builds.json`，维护了两套不一致的基础路线。
- **改动**：
  - [lolhex/data/public.py](file:///Users/wuyupeng/project/aramhex/lolhex/data/public.py)：新增 `PublicStore.unified_core_builds(hero_id)`（优先级：`bands/high/core_builds.json` > `core_builds.json` > 官方资料兜底），`shop_item_stats()` 统一消费该方法；
  - [lolhex/panel.py](file:///Users/wuyupeng/project/aramhex/lolhex/panel.py)：`hero_panel()` 同步改为优先消费 `store.unified_core_builds(hid)`；
  - 桌面主窗口、局内右上角浮窗、局内商店框选现已统一消费同一份基础出装数据，所有局内动态调整（切路线、跳过/取消、已选海克斯联动、敌方针对）均在此基础上实时叠加。

### 2. 对局结束后保留上局队友，支持赛后大厅一键避坑/拉黑与记胜负
- **现象**：对局结束后退回客户端大厅，浮窗里找不到队友避坑/拉黑入口。
- **根因**：`lolhex/engine.py:_on_game_end()` 在游戏窗口关闭时直接调用 `_clear_selection()` 清空了 `match_teammates`。
- **改动**：
  - [lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)：新增 `state["last_match_teammates"]`，`_on_game_end()` 自动转存本局队友直至下把进入选人清空；`set_teammate_tag()`、`set_teammate_note()`、`record_match_outcome()` 同步支持读写 `last_match_teammates`；
  - [lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)：赛后回到大厅存在 `last_match_teammates` 时自动展开一次浮窗，显示「上局队友(N) · 可一键避坑/记胜负」并提供 `🚫避坑:<名字>`、`记胜`、`记负` 按钮。

### 3. 修复局内「跳过装备」未在商店生效，并新增一键「取消推荐 / 恢复推荐」
- **现象**：点击 `[跳过]` 后，商店里该装备依然保留蓝框；玩家自由出装时缺少一键关闭本局框选的取消按钮。
- **根因**：`lolhex/engine.py:scan_shop()` 未读取 `info.get("skipped")`，被跳过装备仍带着 `order` 与 `pick` 进入 `ShopLayer`。
- **改动**：
  - [lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)：`scan_shop()` 对 `skipped=True` 彻底清空 `order/is_next/is_starter/is_component/pick`；新增 `state["shop_recommend_paused"]` 与 `toggle_shop_recommend_paused()`；
  - [lolhex/ui/overlay.py](file:///Users/wuyupeng/project/aramhex/lolhex/ui/overlay.py)：`ShopLayer.paintEvent()` 跳过 `skipped=True` 格子；浮窗新增 **`[跳过本件]`** 与红色 **`[取消推荐]` / `[恢复推荐]`** 链接，点击取消后立刻清空本局商店框选（下局自动恢复）。

### 4. Windows 打包默认管理员权限启动（解决国服 WeGame UAC 屏蔽 `CommandLine`）
- **现象**：国服 WeGame 默认以管理员权限运行 `LeagueClientUx.exe`，普通权限启动海斗帮手时 Windows `Win32_Process` 返回空 `CommandLine`；右键「以管理员身份运行」后实机立刻恢复队友战绩显示。
- **改动**：
  - [packaging/lolhex.spec](file:///Users/wuyupeng/project/aramhex/packaging/lolhex.spec)：`EXE(...)` 开启 `uac_admin=True`，双击 `.exe` 默认以管理员身份启动；
  - [lolhex/lcu_readonly.py](file:///Users/wuyupeng/project/aramhex/lolhex/lcu_readonly.py) & [lolhex/engine.py](file:///Users/wuyupeng/project/aramhex/lolhex/engine.py)：检测到 `LeagueClientUx.exe` 存在但 `CommandLine` 为空时记录 `need_admin` 明确提示，不再误报 `未找到 lockfile`。

---

## 二、验收与不变量检查

- **回归测试**：`QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/test_test15_fixes.py tests/test_lcu_readonly.py tests/test_server_builds.py tests/test_theme.py -q` → **25 passed**（含新增 `test_postgame_preserves_last_match_teammates_for_avoid_and_outcome`、`test_overlay_core_routes_match_shop_stats_for_belveth` 及取消推荐断言）。
- **UI 与红线不变量**：`test_overlay_is_pixel_identical`、`test_server_builds` 全绿；LCU 仍严格仅允许本机 4 条只读 `GET` 白名单，绝不写客户端、不碰 2999/SGP/内存注入。
