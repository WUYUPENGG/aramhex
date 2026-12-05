# Veyra Assist 3.1.1 数据获取方式分析

> 分析对象：`Veyra-Assist-3.1.1-Setup.exe`（NAS `project/aramhex/资料/`）
> 分析方式：**只做静态分析**。在 Docker 里用 Wine 静默安装解包，然后提取二进制中的字符串、接口路径、报错文案、日志模板和 C++ 符号名。
> 程序没在 Windows 上实际运行，也没抓包，所以「请求参数细节」和「调用频率」都是推断。
> 分析日期：2026-12-05
>
> ⚠️ 本文只用来理解竞品实现。其中 LCU / 2999 / SGP 相关做法**违反本项目 `AGENTS.md` 第 16 条**，不能直接照搬，见第 9 节。

---

## 0. 一张图看全貌

```mermaid
flowchart LR
  subgraph Local["本机"]
    LCU["LeagueClientUx：LCU REST + WebSocket，127.0.0.1:随机端口"]
    LIVE["游戏进程：Live Client Data，127.0.0.1:2999"]
    SCREEN["游戏画面：截屏"]
    DB["本地 SQLite 和配置文件"]
  end
  subgraph Remote["远端"]
    SGP["Riot/腾讯 SGP 网关：hn1-k8s-sgp.lol.qq.com:21019 等"]
    QQ["掌盟 mlol.qt.qq.com + game.gtimg.cn"]
    KIT["aramkit 统计包：腾讯云 COS / 自建服务器"]
    VEY["Veyra 自家服务：veyra-assist.com、150.158.35.224"]
  end
  HOST["VeyraNativeHost.exe"]
  LCU --> HOST
  LIVE --> HOST
  SCREEN -->|"CaptureHost + InferenceHost OCR"| HOST
  DB <--> HOST
  HOST -->|"借 LCU 的 token"| SGP
  QQ --> HOST
  KIT --> HOST
  HOST <--> VEY
  HOST -->|"IPC"| UI["WebView2 界面 + Overlay 悬浮层"]
```

## 1. 程序结构

| 组件 | 技术 | 职责 |
|---|---|---|
| `VeyraNativeHost.exe` | C++ / MSVC，x64 | 主进程：负责所有联网和客户端交互、数据整合、自动化，提供 HostBridge IPC |
| `resources/web/` | Vue SPA，跑在 WebView2 里（`https://veyra.local`） | 主界面，只负责展示，不直接联网 |
| `VeyraCaptureHost.exe` | C++ | 截屏，画面帧通过共享内存传给其他进程 |
| `VeyraInferenceHost.exe` | C++ + ONNX Runtime + DirectML | OCR（`PP-OCRv6_det_small` / `ch_PP-OCRv4_rec_mobile`）和卡牌检测（`card-detector.dat`，AES-GCM 加密） |
| `VeyraOverlayHost.exe` | C++ | 游戏内悬浮层：海克斯评分、出装、记分板等 |
| `VeyraUpdater.exe` / `VeyraLauncher.exe` | C++ | 更新和启动 |

进程之间用自定义的 IPC 协议（`urn:veyra:rebuild:message-envelope:v1`，带 JSON Schema）通信，安装清单里标了 `electronFree: true`。

---

## 2. 账号和客户端状态：LCU

### 2.1 怎么找到客户端、拿到凭据

1. **找进程**：枚举 `LeagueClientUx.exe` / `LeagueClient.exe` / `RiotClientServices.exe`。国服还会看 `WeGame.exe`、`WeGameLauncher\launcher.exe`、注册表 `Software\Tencent\LOL`，以及 `RiotClientInstalls.json`。
2. **方式 A：读进程命令行**
   用 `OpenProcess` + `NtQueryInformationProcess` 读出 LeagueClientUx 的启动参数，再解析：
   - `--app-port` / `--remoting-auth-token`：LCU 的端口和密码
   - `--riotclient-app-port` / `--riotclient-auth-token`：Riot Client 的端口和密码
   - `--rso_platform_id`：大区，例如 `HN1`、`TJ100`
3. **方式 B：读 lockfile**
   客户端安装目录下的 `lockfile`，格式为 `LeagueClient:PID:端口:密码:https`。程序会做校验：
   `Incomplete LCU lockfile` / `Invalid LCU lockfile size` / `LCU lockfile has invalid PID or port` / `LCU lockfile owner does not match running LeagueClient.exe`。
   也就是说，它会核对 lockfile 里的 PID 和真正在运行的进程是否一致。
4. **发请求**：`https://127.0.0.1:<port>`，请求头 `Authorization: Basic base64("riot:" + 密码)`，并忽略自签名证书。
5. **实时推送**：连 LCU 的 WebSocket，发送 `[5,"OnJsonApiEvent"]`（WAMP 订阅），之后客户端状态有变化就会推过来，不用轮询。
6. 还会读客户端的 `PersistedSettings.json`，大概率是为了拿客户端的设置项。

### 2.2 用到的账号 / 状态接口

| 数据 | 接口 |
|---|---|
| 当前登录账号（名字、等级、头像、PUUID） | `/lol-summoner/v1/current-summoner`、`/lol-summoner/v1/current-summoner/summoner-profile` |
| 段位 | `/lol-ranked/v1/ranked-stats/{puuid}` |
| 熟练度 | `/lol-champion-mastery/v1/...`、`/champion-mastery/top?count=1` |
| 登录排队状态 | `/lol-login/v1/login-queue-state` |
| 聊天 / 好友 | `/lol-chat/v1/me`、`/lol-chat/v1/friends` |
| 当前所处阶段 | `/lol-gameflow/v1/gameflow-phase`、`/lol-gameflow/v1/session` |
| 选人阶段 | `/lol-champ-select/v1/session`、`/lol-champ-select/v1/pickable-champion-ids` |
| 头像框 / 外观 | `/lol-regalia/v2/current-summoner/regalia`、`/lol-loadouts/v4/...` |
| 客户端地区和语言 | `/riotclient/region-locale` |

`gameflow-phase` 的状态包括：`None / Lobby / Matchmaking / ReadyCheck / ChampSelect / GameStart / InProgress / WaitingForStats / PreEndOfGame / EndOfGame / Reconnect`。
游戏模式包括：`KIWI`（海克斯大乱斗）、`ARAM`、`CHERRY`（斗魂竞技场）、`STRAWBERRY` 等。

### 2.3 静态游戏资料（也从 LCU 拿）

`/lol-game-data/assets/v1/` 下的 `champion-summary.json`、`items.json`、`cherry-augments.json`（海克斯定义）、`perkstyles.json`、`queues.json`、`maps.json`、`strawberry-hub.json`，以及英雄和头像图标。
**好处是数据和客户端版本严格同步，不需要自己维护数据字典。**

---

## 3. 战绩：本地（LCU）和在线（SGP）两条路

日志模板 `history.source local reason=(setting|unsupported|online-failed)` 说明它的策略是：

> **默认先走在线（SGP）。用户在设置里关掉、该服务器不支持、或在线请求失败时，降级到本地（LCU）。**

### 3.1 本地：LCU match-history

| 用途 | 接口 |
|---|---|
| 某个玩家的对局列表 | `/lol-match-history/v1/products/lol/{puuid}/matches?begIndex=0&endIndex=N` |
| 单局详情 | `/lol-match-history/v1/games/{gameId}` |
| 时间线 | `/lol-match-history/v1/game-timelines/{gameId}` |

限制：只能查**当前大区**，条数有限，查别人的战绩可能受隐私设置影响。

### 3.2 在线：SGP（Riot 服务端网关）

1. **拿 token**（全部通过 LCU 取，相当于借用当前登录账号的身份）：
   - `/entitlements/v1/token`
   - `/lol-league-session/v1/league-session-token`
   - `/lol-rso-auth/v1/authorization`
2. **按大区选服务器**：
   - 国服：`https://{hn1-k8s|hn10-k8s|bgp2-k8s|tj100|tj101|gz100|cq100|nj100|pbe|prepbe}-sgp.lol.qq.com:21019`
   - 外服：`https://{kr|na|euw|jp|br|lan|las|oce|tr|ru|tw2|sg2|ph2|th2|vn2|pbe}-red.lol.sgp.pvp.net`，`apne1/apse1/euc1/usw2-red.pp.sgp.pvp.net`
3. **接口**：
   - 战绩：`/match-history-query/v1/products/lol/player/{puuid}/SUMMARY?startIndex=&count=`
   - 单局：`/match-history-query/v1/products/lol/{gameId}/...`
   - 当前对局：`/gsm/v1/ledge/region/...`（gsm = game session manager，可以拿到正在进行的这一局，并核对 `SGP gsm game does not match the current game`）
4. **约束**（来自报错文案）：
   - `SGP requires the current signed-in game account`：必须有已登录的客户端
   - `game account changed during SGP request`：请求过程中如果切换了账号，会中止
   - `SGP returned non-2400 history row`：**只保留队列 2400（海克斯大乱斗）**
   - `cross-region history requires SGP`：跨区查询只能走 SGP

### 3.3 查别人：Riot ID 换 PUUID

- `/lol-summoner/v1/summoners/aliases`（LCU）
- `/player-account/aliases/v1/lookup?gameName=&tagLine=`
- `/player-account/lookup/v1/namesets-for-puuids`：PUUID 换回名字
- `/lol-summoner/v2/summoners/puuid/{puuid}`

### 3.4 本地缓存

SQLite 表 `EncounteredGames(puuid, selfPuuid, region, rsoPlatformId, gameId, updateAt)`：记录「我在哪局遇到过谁」，用来实现「之前遇到过这个人」之类的功能。

---

## 4. 对局中的实时数据

| 数据 | 来源 |
|---|---|
| 自己的属性、血量、等级 | Live Client Data：`https://127.0.0.1:2999/liveclientdata/activeplayer` |
| 双方 10 人（英雄、装备、KDA、召唤师技能） | `/liveclientdata/playerlist` |
| 游戏时间和模式 | `/liveclientdata/gamestats` |
| 海克斯三选一 | **截屏 + OCR + 卡牌检测模型**（2999 接口不提供这个数据） |
| 商店 / 记分板相关的悬浮层定位 | 截屏，并识别游戏窗口位置（`targetClientBounds`） |

截屏节奏分三档：`pace.tier tier=(low|medium|high) fullIntervalMs=(33|100|200)`，即约 30 / 10 / 5 FPS，另有 200ms 一次的哨兵检查。
识别结果里带 `candidateId`、`confidence`、`titleToken`、`descriptionLines`，说明是**用标题匹配加描述文字 OCR 一起投票**来确定是哪张卡。

---

## 5. 统计数据：胜率、梯队、出装

### 5.1 aramkit 统计包（主数据源）

- 地址（会按顺序或互为备用去拉）：
  - `https://veyra-public-1547466884.cos.ap-shanghai.myqcloud.com/aramkit/current.json`（腾讯云 COS）
  - `https://59.110.37.44:18433/aramkit/current.json`
- 流程：`current.json`（版本指针）→ 下载 `data.json`、`combos.json`
- 内容（由字段名推断）：`aramkit.champions[]`（英雄数据，包括 `.summoners`）、`summoners.rank`、`summoners.sampleCount`、`aramkit.summonerSpells`、`aramkit.icons`，还有海克斯的 `tier / winRate / pickRate / combo`，以及出装的 `standardCore`、`augmentRows`
- 约束：`Public data URL must be HTTPS current.json`

### 5.2 掌盟 QQ101（腾讯官方的战绩统计）

- `https://mlol.qt.qq.com/go/battle_info/odp_proxy/fuwen_aram_hero_rank_v2?dtstatdate=YYYYMMDD`：大乱斗英雄排行（按天统计）
- `https://mlol.qt.qq.com/go/battle_info/odp_proxy/fuwen_hero_rank`
- 按英雄拉取并缓存：`runtime.qq101 champion=N (cached|fetched)`
- 如果当天的数据还没生成，会报 `QQ101 overview not published yet (empty R15380)`

### 5.3 英雄名称

- `https://game.gtimg.cn/images/lol/act/img/js/heroList/hero_list.js`：腾讯官网的英雄列表，带中文名和称号

---

## 6. Veyra 自家服务（会上传数据）

| 地址 | 推测用途 |
|---|---|
| `https://veyra-assist.com/client/bootstrap-base.json` | 启动配置：最低版本、下载地址、能否使用核心功能（`bootstrap.block core features`，即远程开关） |
| `https://veyra-assist.com/client/feature-gates.json`、`/api/v1/legacy/feature-gates` | 功能开关（例如 benchGrab） |
| `https://veyra-assist.com/updates/`、`https://47.117.75.158:18433/updates/` | 自动更新，带 `release-manifest.json` 和签名 |
| `https://veyra-assist.com/player-service` | 玩家服务（可能是查询玩家画像） |
| `https://150.158.35.224/v1/match/live`、`/match/end`、`/match/extras` | **上传对局数据**（对局中、结束后） |
| `https://150.158.35.224/v1/mark/query`、`/mark/submit` | 玩家「标记」（例如标记队友或演员），会上传和查询 |

> 也就是说，它的部分统计数据很可能来自**用户上传的对局众包**，数据飞轮就是这么转起来的。

---

## 7. 自动化（会写入客户端，不只是读）

| 功能 | 接口 / 配置项 |
|---|---|
| 自动接受对局 | `/lol-matchmaking/v1/ready-check/accept`，`autoAccept` / `autoAcceptDelay` |
| 大乱斗抢板凳英雄 | `/lol-champ-select/v1/session/bench/swap/{id}`，`benchGrab` / `benchGrabChampions`（由远程 feature-gate 控制） |
| 自动点赞 | `/lol-honor/v1/ballot`、`/lol-honor-v2/v1/ballot/`，`autoHonor` |
| 再来一局 | `/lol-lobby/v2/play-again` |
| 开始匹配 | `/lol-lobby/v2/lobby/matchmaking/search` |
| 重启客户端界面 | `/riotclient/kill-and-restart-ux`、`/riotclient/kill-ux`、`/riotclient/launch-ux` |
| 观战 / 回放 | `/lol-spectator/v1/spectate/launch`、`/lol-replays/v1/rofls/` |

---

## 8. 隐私和合规上值得注意的地方

- 日志脱敏写得很认真：用正则过滤 `remoting-auth-token`、`Bearer/Basic`、JWT、lockfile 内容、puuid 等，诊断包「不导出账号/对局 ID、凭据、聊天和整屏截图」。
- 但它**会把对局数据上传**到 `150.158.35.224`，并且有远程开关可以禁用核心功能。
- SGP 用的是**从客户端借出来的玩家 token**，直接请求 Riot/腾讯的服务端接口。这类接口不对第三方开放，比只读本地 LCU 更敏感。

---

## 9. 对 AramHex 的意义

| Veyra 的能力 | 依赖 | AramHex 现状 / 能否借鉴 |
|---|---|---|
| 登录状态、头像、段位 | LCU | ❌ 违反 `AGENTS.md` 第 16 条（不连 LCU） |
| 战绩（本地） | LCU match-history | ❌ 同上 |
| 战绩（跨区 / 查别人） | LCU token + SGP | ❌ 同上，风险更高 |
| 对局中 10 人信息 | 2999 Live Client | ❌ 第 16 条明确禁止 2999 |
| 海克斯三选一识别 | 截屏 + OCR + 检测模型 | ✅ 和本项目路线一致，可以参考它的「标题 token + 描述行投票」以及分档截屏节奏 |
| 胜率 / 梯队 | aramkit 统计包 + 掌盟 | ✅ 本项目用 `czgreat/aramhex-data`（CC BY-NC 4.0）；掌盟接口属于非公开接口，要慎用 |
| 静态资料 | LCU game-data | 可以改用 CommunityDragon / DDragon 公开 CDN 替代 |
| 自动接受、抢英雄等 | LCU 写操作 | ❌ 不做 |

**结论**：Veyra 的「登录状态 + 战绩」功能完全建立在 LCU（加 SGP）上，本项目按现行约定不能实现。
如果以后要放开，需要先修改 `AGENTS.md` 第 16 条并评估封号风险。建议最多只做**只读**的 `current-summoner` 和本地 `match-history`，不碰 SGP 和任何写操作。

---

## 附：复现分析的步骤

```bash
# 1. 从 NAS 取包（共享目录权限位是 000，复制下来后要 chmod）
scp wuyupeng123@192.168.31.159:/vol2/1000/project/aramhex/资料/Veyra-Assist-3.1.1-Setup.exe .
chmod 644 Veyra-Assist-3.1.1-Setup.exe

# 2. Inno Setup 6.7，innoextract 1.9 和 master 都解不开，改用 Wine 静默安装
docker run --rm --platform linux/amd64 -v "$PWD":/w -w /w debian:trixie-slim sh -c '
  dpkg --add-architecture i386 && apt-get update -qq &&
  apt-get install -y -qq wine wine32:i386 wine64 xvfb xauth &&
  WINEPREFIX=/tmp/wp xvfb-run -a wine Veyra-Assist-3.1.1-Setup.exe \
    /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CURRENTUSER /DIR="Z:\\w\\installed"'

# 3. 提取线索
strings -a -n 6 installed/VeyraNativeHost.exe | grep -E "/lol-|sgp|lockfile|https://"
```

如果要深入到函数级逻辑（lockfile 怎么解析、SGP token 怎么换），可以用 Ghidra 配合 rea（github.com/morluto/rea）对 `VeyraNativeHost.exe` 反编译。
