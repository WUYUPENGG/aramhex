# AramHex（海斗帮手）标准化回归测试流程

> **定位**：每次代码修改、功能迭代或版本发包（打 `test.<N>` / `v*` 标签）前**必须执行**的统一质量门禁，用来防呆——确保任何新改动不会破坏既有画面识别、不会引入关店拖影/识别变慢、不会破坏原有推荐与 UI 契约，也不越过客户端只读红线。

---

## 一、一键执行命令

### 1. 开发过程中快速自检（约 15–20 秒，跑 Gate 1–4）
```bash
.venv/bin/python scripts/run_regression.py --fast
```

### 2. 发包 / 提交前完整回归（约 3 分钟，跑 Gate 1–5 全部 5 道门禁）
```bash
.venv/bin/python scripts/run_regression.py
```

只有终端输出 **`全部通过 ✅ 可以发包`**（退出码 `0`）时，才允许 `git push` 与打测试/正式标签。

---

## 二、5 道自动化门禁与保护范围

| 门禁 | 覆盖范围 | 核心守卫目标 | 关键测试文件 |
|---|---|---|---|
| **Gate 1：核心逻辑与合规** | 海克斯评分、已重随逻辑、出装单一真源、命运武器/耀光联动、LCU/2999 只读白名单 | 防止推荐口径回退、装备池冲突或越权写客户端 | `test_recommend.py`, `test_server_builds.py`, `test_lcu_readonly.py`, `test_test15_fixes.py`, `test_test20_fixes.py`, `test_phase2_live_and_pool.py`, `test_test27_shop_and_reroll.py` |
| **Gate 2：视觉识别与防残影** | P0-1~P0-5、P1-6~P1-11、单列重随连续性、商店 30ms 探针/25ms 独立看门狗、空背包跳过暴力缩放 | 防止改 UI/算法时破坏画面识别稳定性或重新引入按 `P` 关店残影 | `test_p0_build_audit.py`, `test_p0_recognition_protocol.py`, `test_p1_fixes.py`, `test_offer_publish_continuity.py`, `test_sequential_reroll.py`, `test_batch2_vision.py`, `test_test28_minimap_watchdog_lowpower.py` |
| **Gate 3：性能延迟预算与闭环** | 命运武器点击自动采集与首件提权、4K DPI 小地图双边对齐、热路径硬耗时门槛、生产代码静态审计 | 防止新改动偷偷拉长单帧耗时、破坏小地图对齐或遗留敏感信息 | `test_regression_perf_and_vision.py` |
| **Gate 4：UI 契约与几何不变量** | 浮窗像素级主题隔离、选人客户端 ≥360px、焦点归还、多缩放适配、官方快照刷新 | 防止主界面样式泄漏到游戏浮窗、按钮抢游戏焦点或误改 Tab 顺序 | `test_theme.py`, `test_overlay_focus.py`, `test_overlay_fit.py`, `test_overlay_scale.py`, `test_review_113_regressions.py` |
| **Gate 5：全量套件** | 仓库全部 1360+ 用例（0 失败） | 兜底捕获任何跨模块副作用 | 完整 `pytest -q` |

---

## 三、热路径延迟红线（Gate 3 硬门槛）

只要以下任意一项超标，Gate 3 直接阻断发包：

| 热路径 | CI 稳态硬上限 | 本机正常实测 | 保护体验 |
|---|---|---|---|
| 商店顶栏门控 + 指纹比对（4K 条带） | `< 15 ms` | ~0.4 ms | 开店秒出、关店不误判 |
| 独立关店看门狗单步 → Qt 事件直推 | `< 30 ms` | ~0.5 ms | 按 `P` 关店零拖影 |
| 4K 右下角小地图外框检测 | `< 80 ms` | ~7.7 ms | 入局自动校准零卡顿 |
| 空背包 `read_inventory()`（防 5 档暴力搜索） | `6 次匹配`（不触发 30 次） | 6 次 | 开局首开商店不拖影 |
| `recommend.evaluate()` + 已重随修正 | `< 80 ms` | ~2 ms | 三选一秒出评分 |
| `shop_recommendations()` 融合推荐 | `< 80 ms` | ~3 ms | 商店框选与合成件实时同步 |

---

## 四、Windows 实机冒烟清单（每次发测试包后 2 分钟人工核验）

1. **选人界面**：队友战绩正常加载，浮窗宽度 `360px` 不遮挡预选栏与避坑提示；
2. **进局对齐**：对局中浮窗**左右两条竖边与右下角小地图左右外框齐平**；若调过小地图缩放，进局 2 秒后自动校准并写入 `config.json` 长期生效；
3. **首件命运之武器联动**：三选一选完「命运之武器」后，浮窗下方显示 `✓命运之武器`，商店第一件直接高亮该英雄的命运武器最高胜率首件传说装备（紫色 `命运武器` 框 + 浮窗同步显示其合成件）；
4. **海克斯已重随提示**：单卡点过重随后，低胜率卡不再提示「可考虑刷新」，改为 `偏弱 · 已重随` + `改刷「xxx」`；
5. **按 `P` 关店无残影 & 2999 实时属性**：开局首次买完装备按 `P` 瞬间清框无拖影，暴击 ≥80% 且无无尽升级时正确弹出 `⚠ 暴击溢出`。
