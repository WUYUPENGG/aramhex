# AramHex 项目约定（给所有 AI/人读的第一份文件）

改代码前先读这份。它只写**规则和事实**，原理和细节在 `docs/` 里。

## 1. 两个远端，一条 push 推两边

| 角色 | 地址 | 用途 |
|---|---|---|
| **主仓库** | `github.com/WUYUPENGG/aramhex` | 公开仓库、GitHub Actions、Release 下载 |
| **CI 源码** | `http://192.168.31.159:9980/wuyupeng/aramhex.git`（NAS GitLab） | Jenkins 从这里拉代码、GitLab 备份 |
| 上游 | `github.com/czgreat/aramhex`（`upstream`，只 fetch 不 push） | 取标签、合并上游修复 |

**为什么 GitLab 必须有一份**：Jenkins 在 NAS 内网，拉 `github.com` 实测 17KB/s
（11MB 仓库要 10 分钟，常超时），拉同局域网 GitLab 是秒级。没有 GitLab 那份，CI 就跑不动。

### 这台 Mac 已经配好「双推」

`origin` 挂了两个 pushurl，所以**一条命令推两边**：

```bash
git push origin main          # 同时更新 GitHub 和 NAS GitLab
git push origin test.4        # 标签同理
```

GitLab 的凭据在 macOS 钥匙串里（`oauth2` + project access token，到期 2027-11-01），
不用每次输密码。校验两边是否一致：

```bash
git ls-remote origin refs/heads/main | cut -c1-7
git ls-remote http://192.168.31.159:9980/wuyupeng/aramhex.git refs/heads/main | cut -c1-7
```

### 硬规则

1. **用 `git push origin <branch|tag>` 推**，一条命令就够（双推已配好）。
   **不要**用 `git push gitlab ...` 这种写法，也不要只推 GitHub——Jenkins 收不到。
2. **换机器 clone 之后必须先配双推**，否则那边推的东西永远到不了 CI：

   ```bash
   git remote set-url --add --push origin https://github.com/WUYUPENGG/aramhex.git
   git remote set-url --add --push origin http://oauth2@192.168.31.159:9980/wuyupeng/aramhex.git
   ```

3. **不要直接改 main**：开分支 → 推 → 合并。main 是发布线。
4. **不要给 GitLab 加人的写权限**：只有这台 Mac 的钥匙串和一个 project access token 能写。
5. push 完想确认 CI 动没动：Jenkins `http://192.168.31.159:8080/job/aramhex/`，
   正常几十秒内会出现一条 `Started by GitLab push`。
6. GitHub Actions 只是测试和出包，**不负责同步代码**（早期试过自动镜像，为了少一个
   token 和一个 workflow 又撤了，见提交 c92341d 的历史）。

## 2. CI 拓扑

| 位置 | 触发 | 干什么 | 出什么 |
|---|---|---|---|
| GitHub Actions `测试`（`ci.yml`） | push main / PR | Windows 全量测试 | 无 |
| NAS Jenkins `aramhex` | GitLab push（webhook）+ 5 分钟轮询 | Linux 全量测试（Docker） | junit 报告 |
| GitHub Actions `打测试包`（`package.yml`） | 推 `test.<数字>` 标签 / 手动 | 测试 → PyInstaller → 便携版 zip → prerelease | 安装包 |
| GitHub Actions `发版检查`（`release.yml`） | 推 `v*` 标签 | 版本号、内置资料、测试 | 无（1.3.0 起不在这里打包） |

### 硬规则

6. **Windows 包只能在 GitHub Actions 的 `windows-latest` 上打**。NAS 是 Linux，
   PyInstaller 打不出 exe；也不要用 Wine 折腾。
7. **出测试包就推标签**，不要手动跑脚本：

   ```bash
   git tag test.4 && git push origin test.4      # 版本号变成 1.3.0-test.4
   ```

   产物在 `https://github.com/WUYUPENGG/aramhex/releases/tag/test.4`，
   不用登录就能下。`test.1`/`test.2`/`test.3` 已经用掉了，**不要复用测试号**。
8. 测试包**默认只出便携版**：安装包的 AppId 和官方版相同（`packaging/LolHex.iss:14`），
   装上去会被当成官方版升级。要验安装流程才用 Run workflow 取消勾选。
9. **每次代码更新与发包前必须执行标准化 5 道门禁回归流程**（详见 `docs/REGRESSION_TEST_FLOW.md`）：
   - 开发自检（Gate 1–4，约 23 秒）：`.venv/bin/python scripts/run_regression.py --fast`
   - 发包前完整回归（Gate 1–5 含全量 pytest）：`.venv/bin/python scripts/run_regression.py`
   - 期望全量 `1399 passed, 18 skipped`（0 失败，退出码 0；覆盖逻辑/画面识别 P0–P1/热路径延迟预算/UI 几何契约与只读合规静态审计）。任何一道门禁失败**禁止 push 与打标签**。

## 3. 环境事实（别踩）

10. **这台 Mac 用 arm64 的 Python 3.13**：`/usr/local/bin/python3.13` 是 x86_64（Rosetta），
    `onnxruntime==1.30.0` 没有 x86_64 macOS 轮子，装不上。用 `uv venv --python 3.13 .venv`。
11. **NAS 上 `wuyupeng123` 没有 docker 权限**（`sudo` 要密码）。用 docker 的是 Jenkins 容器
    （root + 挂了 socket）。要给 NAS 加镜像，只能 `docker load` 一个 tar。
12. **Jenkins 里别用 `docker run -v <源码目录>`**：Jenkins 在容器里，`/var/jenkins_home`
    在宿主是别的路径，会挂成空目录，pytest 报 `no tests ran`。源码要 COPY 进镜像。
13. **NAS 上 apt/pip 用清华源**，docker 基础镜像已经离线 load 过（`python:3.13-slim`）。
    换源参数不同会让缓存失效，重建约 2 分钟。
14. Jenkins 作业必须钉 `agent { label 'built-in' }`：这个 Jenkins 还挂了一个 `mac-agent`
    节点（就是开发用的 Mac），`agent any` 会把构建派到 Mac 上去。
15. **本机访问 GitHub 走代理 `127.0.0.1:7897`**，已经写进全局 git 配置：

    ```bash
    git config --global http.https://github.com/.proxy http://127.0.0.1:7897
    ```

    所以 `git pull` / `git fetch` / `git push origin` 不用再带 `-c http.proxy=...` 参数，
    实测 1.3 秒拉完。**代理没开时 pull 会卡到超时**，先确认 Clash（7897 端口）在跑。
    只对 github.com 生效，局域网 GitLab 直连，不绕代理。

## 4. 不能做的事

16. **游戏客户端接触红线（严格只读白名单）**：
    - **唯一允许**：
      1. 可选、可一键关闭的**本机 LCU 纯只读 `GET` 战绩查询**（`lolhex/lcu_readonly.py`，优先读 `lockfile`，国服 `lockfile` 为 0 字节时回退 Windows 标准只读 `Win32_Process` 查询 `LeagueClientUx.exe` 启动参数，代码级硬编码只允许 `GET` 与 4 条只读路径：`current-summoner`、`champ-select/v1/session`、`summoners/puuid/*`、`match-history/.../matches`，仅用于查自己与本区队友胜率及避坑预警）。
      2. 可选、可一键关闭的**本机 `127.0.0.1:2999` Live Client Data API 纯只读 `GET`**（`lolhex/live_client.py`，拳头官方公开局内只读接口，代码级硬编码只允许 `GET` 与 2 条只读路径：`/liveclientdata/activeplayer`、`/liveclientdata/playerlist`，仅用于获取己方面板实时属性/暴击率/金币/已购装备，提供暴击溢出预警、750g 属性锻造优先级建议与商店已购装备精准融合）。
    - **继续严禁**：任何 LCU 写操作（抢板凳英雄、自动接受、点赞、发消息、改状态）、借用客户端 Token 直连 SGP 网关、读游戏进程内存、注入、模拟按键。其余画面识别一律走截屏 + 显示。
17. **不把凭据写进仓库**：GitLab 的推送凭据放 macOS 钥匙串，GitHub 的放 GitHub Secrets；
    密码/token 不进代码、不进 `git config` 明文、不进 CI 日志。
18. **不加广告、不做商用功能**：许可证要求非商用，数据源是 CC BY-NC 4.0，
    界面上要保留署名 `海克斯大乱斗统计数据（github.com/czgreat/aramhex-data），CC BY-NC 4.0`。
19. **每轮修改/修复后必须生成修复交接文档（供下一次新会话快速继承）**：
    - **触发时机**：每完成一轮功能迭代、Bug 修复或实机问题排查（含确定下一版待修清单时），必须在 `docs/` 下生成一份独立的记录文档，并同步登记到本文底部「文档索引」第一行。
    - **命名规范**：
      - 修改前/确认好的待修清单：`docs/PLAN_TEST<编号>_FIXES.md`（例如 `docs/PLAN_TEST19_FIXES.md`）；
      - 本轮已完成修复并验证通过的记录：`docs/FIX_TEST<编号>.md`（或在同一份清单中逐项勾选 `✅` 并补充实际改动提交号与测试结果）。
    - **必备内容（参照 `docs/PLAN_TEST19_FIXES.md` 格式）**：
      1. **元信息**：日期、所在分支、基线版本/目标测试标签（核对 `git tag -l "test.*"`，严禁复用已用标签）、实机截图/日志证据路径；
      2. **逐项修改记录**：每项写清「问题现象 / 实锤根因（含具体文件路径与行号） / 具体改动方案与涉及文件」；
      3. **遗留与后续规划**：本轮未做或延后的事项（明确不阻塞本轮发包）；
      4. **验收与不变量检查**：实际执行的测试命令与结果（如 `pytest` 通过/跳过数）、新增单测清单、是否守住 UI 契约与客户端红线。
    - **新会话启动习惯**：每次开新会话接手开发前，先读 `AGENTS.md` 及「文档索引」最顶部最新的一份修复/交接文档，再动手改代码。

## 5. 待办（按顺序）

| 事 | 卡在谁 |
|---|---|
| 改名、换图标、安装包 AppId | 新名：**好哥们布隆**（窗口标题、托盘提示与气泡、新手教程、关于页、命令行提示、启动失败弹窗、EXE 文件描述、安装包显示名已切换）；图标已定稿为**布隆原皮竖大拇指 + 左肩吐舌魄罗终稿（六角海克斯冰盾 + 乌黑八字胡/黑浓眉 + 赤膊肌肉斜挎棕皮带 + 棕皮护腕竖大拇指 + 左肩经典雪白吐舌魄罗）**并更新 `lolhex.ico`/`icon.png`；没动的是标识类名字：单实例锁 `haidoubangshou-single-instance`、配置目录 `%APPDATA%\AramHex`、注册表自启值 `AramHex`、exe 与产物文件名；正式发版前同步换独立安装包 `AppId` |
| 界面重构（深浅色、布局） | 进行中（已完成组件化卡片、英雄排行页、返回键、海克斯图标；后续继续打磨更彻底的苹果风与细化敌方阵容规则） |
| 数据镜像（`lolhex/data/public.py` 的 `DATA_SOURCES`） | 等用户定放哪（NAS 合适） |
| `release.yml` 恢复「打包并发布」 | 改名之后 |

## 6. 文档索引

| 文件 | 讲什么 |
|---|---|
| `docs/FIX_TEST36.md` | **最新修复与加固记录（`test.36`）**：三选一版本说明自动向上折行严格对齐卡片宽度、首帧读空立即冻结鼠标列根治选卡漂移误记（`精怪魔法→歌利亚巨人`）、新增 Tab 记分板 3×2 海克斯图标双重巩固自动校正机制，并修复本机 `2999` 实时属性 `timeout_s` 参数 Bug |
| `docs/FIX_TEST35.md` | `test.35` 修复与交付记录：修复 `26.24` 实测 4 处海克斯公告解析/显示问题（`升级：焚天` 冒号符文独立拆出、`泰坦的坚决` 削弱校准、去残缺括号、三选一单行精简）、刷新 `26.24` 内置快照，并正式纳入「好哥们布隆」改名与布隆+魄罗新图标 |
| `docs/FIX_TEST34.md` | `test.34` 功能交付记录：国服官方版本公告解析（仅海克斯大乱斗专属英雄修正与强化符文改动，自动过滤云顶之弈 + 数据滞后判定）、局内悬浮窗/三选一/符文介绍榜改动提醒，以及首次安装 6 步交互式使用教程 |
| `docs/FIX_TEST33.md` | `test.33` 修复与视觉升级记录：商店选取框与海克斯三选一 OCR 标注框升级为 LoL 主题矢量特效（默认「棱彩圣殿」悬浮能量爪 + 虹彩流光 + 斜向扫光，并内置海克斯精工/极地霜刻/战术战徽/极简经典共 5 套可选，低配省电模式自动静态零开销） |
| `docs/FIX_TEST32.md` | `test.32` 修复与优化记录：修复循环往复误联动朔极之矛、剑圣/赵信非前排校准、破盾巨蛇之牙与四定位重伤（含 AP 赵信 & 全局护盾开关）、局内隐藏手动搜索框与去掉我方阵容行 |
| `docs/FIX_TEST30.md` | `test.30`/`test.31` 修复与回归体系建设记录：命运之武器（`3081`）自动捕获与首件正序提权联动、浮窗左右双边与右下角小地图像素级对齐、以及 5 道门禁自动化回归流程 |
| `docs/REGRESSION_TEST_FLOW.md` | **标准化回归测试流程手册**：5 道自动化门禁（`scripts/run_regression.py`）、热路径延迟硬门槛、静态合规审计与 Windows 实机冒烟清单 |
| `docs/FIX_TEST28.md` | `test.28` 修复与优化记录：对局浮窗宽度对齐右下角小地图（默认 100% + 首次入局自动检测并持久化）、独立 25ms 商店关店看门狗 + 空背包跳过 5 档缩放搜索、后台低优先级 OCR 预热与设置页「低配省电模式」开关 |
| `docs/FIX_TEST27.md` | `test.27` 修复与优化记录：商店「快关慢扫」防残影（30ms 顶栏指纹探针 + 写回前二次核验 + Qt 事件直推 <2ms 隐藏）与海克斯三选一「已重随卡位追踪 + 跨卡位重随建议」 |
| `docs/FIX_TEST26_PHASE2.md` | 第二阶段首版交付与修复记录（`test.26`）：本机 `127.0.0.1:2999` 纯只读实时属性接入、暴击溢出预警（含 `1336 升级：无尽之刃` 豁免）、750g 属性锻造优先级建议、13 类装备池升级海克斯（如 `1996 升级：耀光`）按英雄适配紫色框选 |
| `docs/FIX_TEST25_PHASE1.md` | 第一阶段收尾与修复记录（`test.25`）：LCU 队友合并优先 + `#编号` 去重修复带顿号队友丢战绩、避坑横幅防遮挡、商店接入 `hero_augment_items.json` 与紫色「命运武器/海克斯联动」框、生产代码敏感信息清理与第二阶段规划 |
| `docs/FIX_TEST21.md` | `test.21`–`test.24` 修复记录：核心三件单一真源统一、赛后大厅避坑栏、4K 浮窗缩放与独立跳过/取消按钮栏、Windows 默认管理员权限启动 |
| `docs/FIX_TEST20.md` | `test.20` 已完成修复记录（`1341 passed, 18 skipped`）：Tab/加载页敌我判反修复、海克斯联动改出装、防装池校准、浮窗精简/透明度滑块、浮球拖拽与位置记忆 |
| `docs/PLAN_TEST19_FIXES.md` | `test.19` 实机反馈待修清单（已全部落地于 `docs/FIX_TEST20.md`） |
| `docs/BUILD_DATA_AND_ADAPTIVE_ALGORITHM.md` | 出装数据获取与实时自适应推荐调研报告（含合规边界、数据源对比、两层推荐架构与 `docs/P0_BUILD_AUDIT.md` 审计结论） |
| `docs/HANDOFF_V3.md` | 阶段交接（`test.11` 基线）：`test.9`–`test.11` 全量改动汇总、商店防闪烁 4 层流水线与分类导航、Tab 记分板动态威胁、选人阵容补位、以及后续 Tab 深化/海克斯×出装联动/演进路线图 |
| `docs/HANDOFF_V2.md` | 上一阶段交接（`test.8` 基线）：早期实机痛点梳理与布隆终稿重绘规格 |
| `docs/DELIVERY_NEXT_PHASE.md` | 本次评审交付：真实状态、推荐实施顺序、测试不变量、素材要求与验收清单 |
| `docs/HANDOFF.md` | 早期项目来龙去脉、调研结论、初始 8 项工作、打包的坑 |
| `docs/ROADMAP.md` | 界面重构和新功能的可行性、从哪下手、没验证的事 |
| `docs/ENVIRONMENT.md` | 两套环境怎么搭、CI 怎么跑、踩过的坑、出包和下载 |
| `docs/DEVELOPMENT.md` | 目录结构、代码原则、测试、打包、发版流程 |
| `CHANGELOG.md` | 每个版本改了什么 |
