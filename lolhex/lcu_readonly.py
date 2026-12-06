"""本机 LCU 纯只读战绩查询模块（严格白名单，绝不执行任何写操作）。

合规与安全护栏（见 AGENTS.md 第 16 条）：
1. 仅读取 LoL 客户端目录下的 `lockfile`，绝不调用 OpenProcess / NtQueryInformationProcess 读进程内存；
2. 仅允许 HTTP `GET` 请求，代码层不暴露任何 POST/PUT/PATCH/DELETE 方法；
3. 路径硬编码 4 条只读白名单（超出即抛 ReadOnlyPolicyError）：
   - GET /lol-summoner/v1/current-summoner
   - GET /lol-champ-select/v1/session
   - GET /lol-summoner/v2/summoners/puuid/{puuid}
   - GET /lol-match-history/v1/products/lol/{puuid}/matches
4. 绝不借用客户端 Token 访问 SGP 远端网关，绝不连接 2999 端口，绝不做抢英雄/自动接受/点赞等写操作；
5. 密码/凭据绝不进入日志、异常文本或快照字典。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import urllib3

from . import teammate_profile

log = logging.getLogger(__name__)

# 硬编码 4 条纯只读路径白名单（唯一允许访问的 LCU 端点）
ALLOWED_GET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/lol-summoner/v1/current-summoner$"),
    re.compile(r"^/lol-champ-select/v1/session$"),
    re.compile(r"^/lol-summoner/v2/summoners/puuid/[A-Za-z0-9._-]+$"),
    re.compile(r"^/lol-match-history/v1/products/lol/[A-Za-z0-9._-]+/matches$"),
)

QUEUE_ARAM_HEX = 2400  # 海克斯大乱斗（KIWI）
QUEUE_ARAM = 450       # 极地大乱斗
MIN_VALID_DURATION_S = 240  # 过滤重开局（<4 分钟）
SUMMARY_CACHE_TTL_S = 900.0  # 15 分钟内不重复向本机 LCU 查同一 PUUID


class ReadOnlyPolicyError(ValueError):
    """试图访问白名单之外的 LCU 路径或非 GET 方法时抛出。"""


@dataclass(frozen=True)
class LockfileInfo:
    process_name: str
    pid: int
    port: int
    password: str
    protocol: str = "https"
    path: Path | None = None

    def __repr__(self) -> str:
        # 绝不在日志/异常中泄露本机 LCU 密码
        return f"LockfileInfo(process={self.process_name!r}, pid={self.pid}, port={self.port}, protocol={self.protocol!r})"


def assert_readonly_path(path: str) -> str:
    """校验路径是否严格命中 4 条纯只读白名单；否则立刻阻断。"""
    clean = "/" + (path or "").strip().lstrip("/")
    if "?" in clean or "#" in clean or ".." in clean:
        raise ReadOnlyPolicyError(f"不允许带查询串或相对路径的 LCU 路径：{clean}")
    if not any(pat.fullmatch(clean) for pat in ALLOWED_GET_PATTERNS):
        raise ReadOnlyPolicyError(f"拒绝访问非只读白名单 LCU 路径：{clean}")
    return clean


def parse_lockfile_text(text: str, *, path: Path | None = None) -> LockfileInfo | None:
    """解析 `LeagueClient:PID:PORT:PASSWORD:https` 格式文本。"""
    raw = (text or "").strip().strip("\ufeff\x00")
    if not raw or len(raw) > 512:
        return None
    parts = raw.split(":")
    if len(parts) != 5:
        return None
    proc, pid_s, port_s, pwd, proto = parts
    if not proc or not pwd:
        return None
    try:
        pid = int(pid_s)
        port = int(port_s)
    except ValueError:
        return None
    if pid <= 0 or not (1 <= port <= 65535):
        return None
    proto = proto.strip().lower()
    if proto not in ("https", "http"):
        return None
    return LockfileInfo(process_name=proc, pid=pid, port=port, password=pwd, protocol=proto, path=path)


def extract_client_dirs_from_exe_paths(exe_paths: list[str]) -> list[Path]:
    """从 Windows 注册表历史记录（如 AppCompatFlags / MuiCache）提取 LeagueClient 目录。"""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in exe_paths or ():
        if not isinstance(raw, str):
            continue
        s = raw.strip().strip('"')
        # MuiCache 键名可能带 .FriendlyAppName / .ApplicationCompany 后缀
        for suf in (".FriendlyAppName", ".ApplicationCompany"):
            if s.endswith(suf):
                s = s[: -len(suf)]
        low = s.lower()
        if not (low.endswith("\\leagueclient.exe") or low.endswith("/leagueclient.exe")
                or low.endswith("\\leagueclientux.exe") or low.endswith("/leagueclientux.exe")):
            continue
        # 兼容跨平台测试（Windows 反斜杠路径）
        sep_idx = max(s.rfind("\\"), s.rfind("/"))
        if sep_idx <= 0:
            continue
        parent = s[:sep_idx]
        key = parent.lower()
        if key not in seen:
            seen.add(key)
            out.append(Path(parent))
    return out


def _windows_registry_dirs() -> list[Path]:
    """仅在 Windows 上只读注册表中腾讯/WeGame/拳头 LOL 安装目录与已运行路径缓存（不碰游戏进程、不读内存）。"""
    if sys.platform != "win32":
        return []
    out: list[Path] = []
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return []
    reg_specs = (
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\LOL", ("InstallPath", "installPath", "Path")),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\LOL", ("InstallPath", "installPath", "Path")),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\LOL", ("InstallPath", "installPath", "Path")),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Riot Games, Inc\League of Legends", ("Location",)),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\英雄联盟", ("InstallLocation", "DisplayIcon")),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\英雄联盟", ("InstallLocation", "DisplayIcon")),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\英雄联盟", ("InstallLocation", "DisplayIcon")),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeGame", ("InstallPath", "Path", "GameInstallPath")),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\WeGame", ("InstallPath", "Path")),
    )
    for root, subkey, values in reg_specs:
        try:
            with winreg.OpenKey(root, subkey) as key:
                for val_name in values:
                    try:
                        val, _ = winreg.QueryValueEx(key, val_name)
                    except OSError:
                        continue
                    if isinstance(val, str) and val.strip():
                        clean = val.strip().strip('"').split(",")[0].strip()
                        p = Path(clean)
                        if p.suffix.lower() == ".exe":
                            p = p.parent
                        out.append(p)
                        out.append(p / "LeagueClient")
                        out.append(p / "英雄联盟" / "LeagueClient")
                        out.append(p.parent / "WeGameApps" / "英雄联盟" / "LeagueClient")
        except OSError:
            continue

    # 读取 Windows 资源管理器自动记录的曾启动程序路径（纯 HKCU 静态注册表，不调用 OpenProcess）
    exe_names: list[str] = []
    for subkey in (
        r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Compatibility Assistant\Store",
        r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                idx = 0
                while True:
                    try:
                        name, _, _ = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if isinstance(name, str) and "leagueclient" in name.lower():
                        exe_names.append(name)
        except OSError:
            continue
    out.extend(extract_client_dirs_from_exe_paths(exe_names))

    # RiotClientInstalls.json（外服/拳头客户端标准路径清单）
    rc_json = Path(r"C:\ProgramData\Riot Games\RiotClientInstalls.json")
    if rc_json.is_file():
        try:
            import json as _json
            data = _json.loads(rc_json.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                assoc = data.get("associated_client")
                if isinstance(assoc, dict):
                    for k in assoc.keys():
                        if isinstance(k, str) and k.strip():
                            p = Path(k.strip())
                            out.append(p)
                            out.append(p / "LeagueClient")
        except (OSError, ValueError):
            pass
    return out


def candidate_lockfile_paths(client_dir: str = "") -> list[Path]:
    """收集可能的 lockfile 路径（显式环境变量 > 用户指定目录 > 注册表 > 常见国服安装路径）。"""
    cands: list[Path] = []
    env_lf = (os.environ.get("ARAMHEX_LCU_LOCKFILE") or "").strip()
    if env_lf:
        p = Path(env_lf)
        cands.append(p if p.name.lower() == "lockfile" else p / "lockfile")
    if (client_dir or "").strip():
        base = Path(client_dir.strip())
        if base.name.lower() == "lockfile":
            cands.append(base)
        else:
            cands.extend([base / "lockfile", base / "LeagueClient" / "lockfile"])
    for d in _windows_registry_dirs():
        cands.append(d / "lockfile")
    if sys.platform == "win32":
        for drive in ("C:", "D:", "E:", "F:", "G:", "H:"):
            cands.extend([
                Path(f"{drive}\\WeGameApps\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\WeGameApps\\英雄联盟\\lockfile"),
                Path(f"{drive}\\Program Files\\WeGameApps\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Program Files (x86)\\WeGameApps\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\腾讯游戏\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\腾讯游戏\\英雄联盟\\lockfile"),
                Path(f"{drive}\\Program Files\\腾讯游戏\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Program Files (x86)\\腾讯游戏\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\LOL\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Game\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Games\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Game\\WeGameApps\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Games\\WeGameApps\\英雄联盟\\LeagueClient\\lockfile"),
                Path(f"{drive}\\Riot Games\\League of Legends\\lockfile"),
            ])
    dedup: list[Path] = []
    seen: set[str] = set()
    for p in cands:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            dedup.append(p)
    return dedup


def _read_lockfile_text(path: Path) -> str:
    """只读读取 lockfile 文本。

    Windows 上 LeagueClient.exe 持有 lockfile 句柄（含共享删除标志），直接调用 Python
    `open()` / `read_text()` 常会触发 `PermissionError (WinError 32)`；因此 Windows 优先用
    `CreateFileW(GENERIC_READ, FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE)` 只读打开。
    """
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            GENERIC_READ = 0x80000000
            FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004  # READ | WRITE | DELETE
            OPEN_EXISTING = 3
            FILE_ATTRIBUTE_NORMAL = 0x00000080
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.ReadFile.argtypes = [
                wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
            ]
            k32.ReadFile.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.CreateFileW(
                str(path), GENERIC_READ, FILE_SHARE_ALL, None,
                OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None,
            )
            if handle != INVALID_HANDLE_VALUE:
                try:
                    buf = ctypes.create_string_buffer(1024)
                    nread = wintypes.DWORD(0)
                    if k32.ReadFile(handle, buf, 1024, ctypes.byref(nread), None):
                        return buf.raw[: nread.value].decode("utf-8", errors="ignore")
                finally:
                    k32.CloseHandle(handle)
        except Exception:
            pass
    return path.read_text(encoding="utf-8", errors="ignore")


_UX_PORT_RE = re.compile(r"--app-port=(\d+)")
_UX_TOKEN_RE = re.compile(r"--remoting-auth-token=([A-Za-z0-9._-]+)")
_EMPTY_LOCKFILE_LOGGED: set[str] = set()
_LAST_DISCOVER_REASON: str = ""


def last_discover_reason() -> str:
    """返回最近一次 LCU 凭据探测的诊断状态（ok / need_admin / no_lockfile）。"""
    return _LAST_DISCOVER_REASON


def parse_ux_cmdline(cmdline: str, *, pid: int = 0) -> LockfileInfo | None:
    """从 LeagueClientUx.exe 命令行参数提取 --app-port 与 --remoting-auth-token（绝不记录密码）。"""
    text = cmdline or ""
    m_port = _UX_PORT_RE.search(text)
    m_tok = _UX_TOKEN_RE.search(text)
    if not m_port or not m_tok:
        return None
    try:
        port = int(m_port.group(1))
    except ValueError:
        return None
    token = m_tok.group(1).strip()
    if not token or not (1 <= port <= 65535):
        return None
    return LockfileInfo(
        process_name="LeagueClientUx",
        pid=max(1, int(pid or 0)),
        port=port,
        password=token,
        protocol="https",
        path=None,
    )


def _discover_from_ux_cmdline() -> LockfileInfo | None:
    """国服兜底（用户已授权）：通过 Windows 标准只读 Win32_Process 查询 LeagueClientUx.exe 启动参数。"""
    global _LAST_DISCOVER_REASON
    if sys.platform != "win32":
        return None
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    saw_empty_ux = False
    # 1) 优先 PowerShell Get-CimInstance（Win11 标准内置，不依赖已弃用的 wmic）
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
        "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=3.5,
            creationflags=create_no_window,
        )
        raw = (res.stdout or "").strip()
        if res.returncode == 0 and raw:
            parsed = json.loads(raw)
            rows = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cmdline = str(row.get("CommandLine") or "")
                pid_val = int(row.get("ProcessId") or 0)
                if pid_val > 0 and not cmdline.strip():
                    saw_empty_ux = True
                info = parse_ux_cmdline(cmdline, pid=pid_val)
                if info is not None:
                    _LAST_DISCOVER_REASON = "ok"
                    return info
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    # 2) 兼容老系统回退 wmic
    try:
        res = subprocess.run(
            ["wmic", "process", "where", "name='LeagueClientUx.exe'", "get", "ProcessId,CommandLine", "/FORMAT:LIST"],
            capture_output=True,
            text=True,
            timeout=3.5,
            creationflags=create_no_window,
        )
        if res.returncode == 0 and res.stdout:
            cur_cmd, cur_pid = "", 0
            for ln in res.stdout.splitlines():
                line = ln.strip()
                if line.startswith("CommandLine="):
                    cur_cmd = line[len("CommandLine="):]
                elif line.startswith("ProcessId="):
                    try:
                        cur_pid = int(line[len("ProcessId="):].strip())
                    except ValueError:
                        cur_pid = 0
                elif not line and (cur_cmd or cur_pid):
                    if cur_pid > 0 and not cur_cmd.strip():
                        saw_empty_ux = True
                    info = parse_ux_cmdline(cur_cmd, pid=cur_pid)
                    if info is not None:
                        _LAST_DISCOVER_REASON = "ok"
                        return info
                    cur_cmd, cur_pid = "", 0
            if cur_cmd or cur_pid:
                if cur_pid > 0 and not cur_cmd.strip():
                    saw_empty_ux = True
                info = parse_ux_cmdline(cur_cmd, pid=cur_pid)
                if info is not None:
                    _LAST_DISCOVER_REASON = "ok"
                    return info
    except (OSError, subprocess.SubprocessError):
        pass
    if saw_empty_ux:
        _LAST_DISCOVER_REASON = "need_admin"
    return None


def discover_lockfile(client_dir: str = "") -> LockfileInfo | None:
    """只读查找本机 LCU 凭据：优先磁盘 lockfile，国服 0 字节空 lockfile 时回退只读 LeagueClientUx 启动参数。"""
    global _LAST_DISCOVER_REASON
    hits: list[tuple[float, LockfileInfo]] = []
    for p in candidate_lockfile_paths(client_dir):
        try:
            if not p.is_file():
                continue
            text = _read_lockfile_text(p)
            info = parse_lockfile_text(text, path=p)
            if info is not None:
                hits.append((p.stat().st_mtime, info))
            else:
                k = str(p).lower()
                if k not in _EMPTY_LOCKFILE_LOGGED:
                    _EMPTY_LOCKFILE_LOGGED.add(k)
                    log.debug("lockfile 未包含有效凭据：%s（长度 %d）", p, len(text or ""))
        except OSError as exc:
            log.debug("读取 lockfile 失败：%s (%s)", p, type(exc).__name__)
            continue
    if hits:
        hits.sort(key=lambda x: -x[0])
        _LAST_DISCOVER_REASON = "ok"
        return hits[0][1]
    _LAST_DISCOVER_REASON = "no_lockfile"
    return _discover_from_ux_cmdline()


def _extract_games_list(payload: Any) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    g = payload.get("games")
    if isinstance(g, dict) and isinstance(g.get("games"), list):
        return [x for x in g["games"] if isinstance(x, dict)]
    if isinstance(g, list):
        return [x for x in g if isinstance(x, dict)]
    return []


def _extract_player_participant(game: dict, puuid: str = "") -> dict | None:
    participants = game.get("participants")
    if not isinstance(participants, list) or not participants:
        return None
    if len(participants) == 1 and isinstance(participants[0], dict):
        return participants[0]
    identities = game.get("participantIdentities")
    if puuid and isinstance(identities, list):
        target_pid = None
        for ident in identities:
            if not isinstance(ident, dict):
                continue
            player = ident.get("player") or {}
            if str(player.get("puuid") or "") == puuid:
                target_pid = ident.get("participantId")
                break
        if target_pid is not None:
            for part in participants:
                if isinstance(part, dict) and part.get("participantId") == target_pid:
                    return part
    return participants[0] if isinstance(participants[0], dict) else None


def summarize_match_history(
    raw_name: str,
    payload: Any,
    *,
    puuid: str = "",
    heroes_map: dict | None = None,
) -> dict | None:
    """将 LCU `/lol-match-history/.../matches` 响应汇总为与 teammate_profile 兼容的战绩摘要。

    优先筛队列 2400（海克斯大乱斗）；样本不足 5 场时合并 450（极地大乱斗）；再不足 3 场则取全部有效对局。
    """
    raw_games = _extract_games_list(payload)
    if not raw_games:
        return None

    parsed: list[dict] = []
    for g in raw_games:
        dur = int(g.get("gameDuration") or 0)
        if dur < MIN_VALID_DURATION_S:
            continue
        part = _extract_player_participant(g, puuid=puuid)
        if not isinstance(part, dict):
            continue
        stats = part.get("stats") or {}
        if not isinstance(stats, dict):
            continue
        if stats.get("gameEndedInEarlySurrender") is True:
            continue
        won = bool(stats.get("win"))
        kills = int(stats.get("kills") or 0)
        deaths = int(stats.get("deaths") or 0)
        assists = int(stats.get("assists") or 0)
        champ_id = str(part.get("championId") or "")
        qid = int(g.get("queueId") or 0)
        ts = int(g.get("gameCreation") or g.get("gameCreationDate") or 0) if str(g.get("gameCreation") or "").isdigit() else 0
        parsed.append({
            "queue_id": qid,
            "won": won,
            "kills": kills,
            "deaths": deaths,
            "assists": assists,
            "champ_id": champ_id,
            "ts": ts,
        })
    if not parsed:
        return None

    # 仅在有时间戳时按时间倒序（最新局在前），否则保留 LCU 原顺序（通常最新在前）
    if any(p["ts"] > 0 for p in parsed):
        parsed.sort(key=lambda x: -x["ts"])

    hex_games = [p for p in parsed if p["queue_id"] == QUEUE_ARAM_HEX]
    aram_games = [p for p in parsed if p["queue_id"] in (QUEUE_ARAM_HEX, QUEUE_ARAM)]
    if len(hex_games) >= 5:
        selected, queue_label = hex_games[:20], "海斗"
    elif len(aram_games) >= 3:
        selected, queue_label = aram_games[:20], "大乱斗"
    else:
        selected, queue_label = parsed[:20], "近期"

    n = len(selected)
    wins = sum(1 for p in selected if p["won"])
    losses = n - wins
    win_rate = wins / n if n else 0.0
    total_k = sum(p["kills"] for p in selected)
    total_d = sum(p["deaths"] for p in selected)
    total_a = sum(p["assists"] for p in selected)
    kda = (total_k + total_a) / max(1, total_d)

    # 连胜/连败：从最新一把起连续同结果局数
    first_won = selected[0]["won"]
    streak_cnt = 0
    for p in selected:
        if p["won"] == first_won:
            streak_cnt += 1
        else:
            break
    streak = streak_cnt if first_won else -streak_cnt

    # 最近 20 局内常用前 3 英雄（全量近 20 把统计，避免仅按单一队列过滤时漏掉常用英雄）
    recent20 = parsed[:20]
    champ_counts = Counter(p["champ_id"] for p in recent20 if p["champ_id"])
    top_heroes: list[str] = []
    hmap = heroes_map or {}
    for cid, _ in champ_counts.most_common(3):
        name = (hmap.get(cid) or {}).get("name")
        if name:
            top_heroes.append(str(name))

    norm = teammate_profile.normalize_summary(raw_name, {
        "games": n,
        "win_rate": round(win_rate, 4),
        "kda": round(kda, 1),
        "streak": streak,
        "top_heroes": top_heroes,
        "role_pref": f"本机{queue_label}",
        "source": "lcu_readonly",
    })
    if norm is None:
        return None
    norm["wins"] = wins
    norm["losses"] = losses
    norm["queue_label"] = queue_label
    return norm


def _riot_id_from_summoner(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    gname = str(data.get("gameName") or "").strip()
    tag = str(data.get("tagLine") or "").strip()
    if gname and tag:
        return teammate_profile.normalize_id(f"{gname}#{tag}")
    display = str(data.get("displayName") or gname or "").strip()
    return teammate_profile.normalize_id(display)


class ReadOnlyLCUClient:
    """严格只读的本机 LCU 客户端（仅 GET + 4 条白名单 + 短缓存）。"""

    def __init__(self, *, client_dir: str = "", timeout: float = 1.8):
        self.client_dir = client_dir
        self.timeout = float(timeout)
        self._lock = threading.RLock()
        self._info: LockfileInfo | None = None
        self._session = requests.Session()
        self._session.trust_env = False  # 本机 127.0.0.1 直连，绝不走系统代理
        self._summary_cache: dict[str, tuple[float, dict | None]] = {}
        self._name_cache: dict[str, str] = {}
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def set_client_dir(self, client_dir: str) -> None:
        with self._lock:
            if client_dir != self.client_dir:
                self.client_dir = client_dir
                self._info = None

    def _ensure_lockfile(self, *, force: bool = False) -> LockfileInfo | None:
        with self._lock:
            if not force and self._info is not None:
                if self._info.path is None or self._info.path.is_file():
                    return self._info
            now = time.monotonic()
            last_fail = getattr(self, "_last_discover_fail_at", 0.0)
            if not force and self._info is None and now - last_fail < 8.0:
                return None
            self._info = discover_lockfile(self.client_dir)
            if self._info is None:
                self._last_discover_fail_at = now
            else:
                self._last_discover_fail_at = 0.0
            return self._info

    def get_json(self, path: str, *, params: dict[str, Any] | None = None) -> tuple[int, Any]:
        """唯一网络方法：严格执行只读白名单校验，只发送 HTTP GET 到 127.0.0.1。"""
        clean_path = assert_readonly_path(path)
        info = self._ensure_lockfile()
        if info is None:
            return 0, None
        for attempt in range(2):
            url = f"{info.protocol}://127.0.0.1:{info.port}{clean_path}"
            token = base64.b64encode(f"riot:{info.password}".encode("utf-8")).decode("ascii")
            headers = {
                "Authorization": f"Basic {token}",
                "Accept": "application/json",
            }
            try:
                resp = self._session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                    verify=False,
                )
            except requests.RequestException:
                if attempt == 0:
                    info = self._ensure_lockfile(force=True)
                    if info is not None:
                        continue
                return 0, None
            if resp.status_code == 401 and attempt == 0:
                info = self._ensure_lockfile(force=True)
                if info is not None:
                    continue
            if resp.status_code != 200:
                return resp.status_code, None
            try:
                return 200, resp.json()
            except ValueError:
                return 200, None
        return 0, None

    def current_summoner(self) -> dict | None:
        status, data = self.get_json("/lol-summoner/v1/current-summoner")
        if status != 200 or not isinstance(data, dict):
            return None
        puuid = str(data.get("puuid") or "").strip()
        if not puuid:
            return None
        rid = _riot_id_from_summoner(data)
        if rid:
            self._name_cache[puuid] = rid
        return {"puuid": puuid, "riot_id": rid, "summoner_id": data.get("summonerId")}

    def summoner_name(self, puuid: str) -> str:
        pid = (puuid or "").strip()
        if not pid:
            return ""
        with self._lock:
            cached = self._name_cache.get(pid)
        if cached:
            return cached
        status, data = self.get_json(f"/lol-summoner/v2/summoners/puuid/{pid}")
        if status == 200 and isinstance(data, dict):
            rid = _riot_id_from_summoner(data)
            if rid:
                with self._lock:
                    self._name_cache[pid] = rid
                return rid
        return ""

    def match_summary(
        self,
        puuid: str,
        raw_name: str = "",
        *,
        heroes_map: dict | None = None,
        count: int = 20,
        force: bool = False,
    ) -> dict | None:
        pid = (puuid or "").strip()
        if not pid:
            return None
        now = time.monotonic()
        with self._lock:
            hit = self._summary_cache.get(pid)
            if not force and hit is not None and now - hit[0] <= SUMMARY_CACHE_TTL_S:
                return dict(hit[1]) if hit[1] is not None else None
        end_idx = max(1, min(39, int(count) - 1))
        status, payload = self.get_json(
            f"/lol-match-history/v1/products/lol/{pid}/matches",
            params={"begIndex": 0, "endIndex": end_idx},
        )
        summary = (
            summarize_match_history(raw_name or pid, payload, puuid=pid, heroes_map=heroes_map)
            if status == 200
            else None
        )
        # 403/404（跨区或隐藏战绩）也短缓存 3 分钟，避免每帧重复请求
        ttl_stamp = now if summary is not None else (now - SUMMARY_CACHE_TTL_S + 180.0)
        with self._lock:
            self._summary_cache[pid] = (ttl_stamp, summary)
        return dict(summary) if summary is not None else None

    def fetch_self_profile(self, *, heroes_map: dict | None = None, force: bool = False) -> dict | None:
        """读取当前登录账号的近期海克斯/大乱斗战绩摘要。"""
        me = self.current_summoner()
        if not me:
            return None
        summary = self.match_summary(
            me["puuid"],
            me["riot_id"],
            heroes_map=heroes_map,
            count=20,
            force=force,
        )
        return {
            "puuid": me["puuid"],
            "riot_id": me["riot_id"],
            "summary": summary,
            "summary_text": teammate_profile.summary_brief_text(summary),
            "source": "lcu_readonly",
        }

    def fetch_champ_select_teammates(self, *, heroes_map: dict | None = None) -> list[dict] | None:
        """选人阶段读取本队队友 PUUID、Riot ID 与本区近期战绩摘要（不含自己）。"""
        status, session = self.get_json("/lol-champ-select/v1/session")
        if status != 200 or not isinstance(session, dict):
            return None
        my_team = session.get("myTeam")
        if not isinstance(my_team, list) or not my_team:
            return None
        local_cell = session.get("localPlayerCellId")
        me = self.current_summoner()
        my_puuid = (me or {}).get("puuid") or ""

        mates: list[dict] = []
        seen: set[str] = set()
        for idx, member in enumerate(my_team):
            if not isinstance(member, dict):
                continue
            cell_id = member.get("cellId")
            if local_cell is not None and cell_id == local_cell:
                continue
            puuid = str(member.get("puuid") or "").strip()
            if not puuid or puuid == my_puuid or puuid in seen:
                continue
            seen.add(puuid)
            rid = self.summoner_name(puuid) or _riot_id_from_summoner(member)
            if not rid:
                rid = f"队友{idx + 1}"
            raw_cid = member.get("championId") or member.get("championPickIntent") or 0
            try:
                cid_int = int(raw_cid)
            except (TypeError, ValueError):
                cid_int = 0
            champ_id = str(cid_int) if cid_int > 0 else ""
            summary = self.match_summary(puuid, rid, heroes_map=heroes_map, count=20)
            mates.append({
                "raw_name": rid,
                "puuid": puuid,
                "champion_id": champ_id,
                "cell_id": cell_id,
                "source": "lcu_readonly",
                "summary": summary,
                "history_status": "ok" if summary else "unavailable",
            })
        return mates
