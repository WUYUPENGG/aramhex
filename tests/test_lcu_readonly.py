"""本机 LCU 纯只读战绩查询（lolhex/lcu_readonly.py）、避坑重逢秒退预警与同队胜负统计测试。"""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lolhex import lcu_readonly, teammate_profile
from lolhex.config import Settings
from lolhex.engine import Engine


def test_lcu_readonly_policy_blocks_all_writes_sgp_and_non_whitelist():
    """代码级硬编码只读白名单：抢英雄/自动接受/SGP token/聊天等路径一律抛出 ReadOnlyPolicyError。"""
    # 4 条白名单路径允许通过
    assert lcu_readonly.assert_readonly_path("/lol-summoner/v1/current-summoner") == "/lol-summoner/v1/current-summoner"
    assert lcu_readonly.assert_readonly_path("/lol-champ-select/v1/session") == "/lol-champ-select/v1/session"
    assert lcu_readonly.assert_readonly_path("/lol-summoner/v2/summoners/puuid/abc-123_XYZ") == "/lol-summoner/v2/summoners/puuid/abc-123_XYZ"
    assert (
        lcu_readonly.assert_readonly_path("/lol-match-history/v1/products/lol/abc-123/matches")
        == "/lol-match-history/v1/products/lol/abc-123/matches"
    )

    forbidden = [
        "/lol-champ-select/v1/session/bench/swap/103",
        "/lol-matchmaking/v1/ready-check/accept",
        "/lol-honor-v2/v1/ballot",
        "/entitlements/v1/token",
        "/lol-league-session/v1/league-session-token",
        "/lol-rso-auth/v1/authorization",
        "/lol-chat/v1/me",
        "/lol-lobby/v2/play-again",
        "/lol-summoner/v1/current-summoner?x=1",
        "/lol-summoner/v2/summoners/puuid/../session",
    ]
    for path in forbidden:
        with pytest.raises(lcu_readonly.ReadOnlyPolicyError):
            lcu_readonly.assert_readonly_path(path)

    # ReadOnlyLCUClient 不暴露任何 HTTP 写方法
    cli = lcu_readonly.ReadOnlyLCUClient()
    for method_name in ("post", "put", "patch", "delete", "post_json", "put_json", "request"):
        assert not hasattr(cli, method_name)

    # LockfileInfo.__repr__ 绝不泄露密码
    info = lcu_readonly.parse_lockfile_text("LeagueClient:12345:54321:SuperSecretPwd:https")
    assert info is not None and info.port == 54321
    assert "SuperSecretPwd" not in repr(info)


def test_default_settings_enable_readonly_lcu_and_pinned_overlay():
    s = Settings()
    assert s.lcu_readonly_history is True
    assert s.overlay is True
    assert s.overlay_pin_panel is True
    assert s.overlay_pin_button is True


def _make_match(queue_id: int, won: bool, k: int, d: int, a: int, champ_id: int, ts: int, duration: int = 1000) -> dict:
    return {
        "queueId": queue_id,
        "gameDuration": duration,
        "gameCreation": ts,
        "participants": [
            {
                "participantId": 1,
                "championId": champ_id,
                "stats": {"win": won, "kills": k, "deaths": d, "assists": a},
            }
        ],
    }


def test_lcu_readonly_end_to_end_self_teammates_blacklist_and_dodge_banner(tmp_path, monkeypatch):
    """端到端模拟本机 LCU：查自己战绩 + 查选人 3 队友（正常/低胜率连败/跨区403降级）+ 避坑拉黑 + 选人红色预警横幅。"""
    PySide6 = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QImage
    from lolhex.ui.overlay import ChampSelectLayer, ControlPanel
    from lolhex.vision import window

    app = PySide6.QApplication.instance() or PySide6.QApplication([])

    expected_auth = "Basic " + base64.b64encode(b"riot:test-token-987").decode("ascii")
    seen_methods: list[str] = []

    self_games = [
        _make_match(2400, True, 12, 4, 15, 103, 1000 + i) for i in range(6)
    ] + [
        _make_match(2400, False, 6, 6, 10, 99, 900 + i) for i in range(4)
    ]
    bad_mate_games = [
        # 最新 4 场全负（4 连败），共 10 场仅 3 胜（30% 胜率）
        _make_match(2400, False, 1, 10, 4, 67, 2000 - i) for i in range(4)
    ] + [
        _make_match(2400, True, 5, 6, 8, 51, 1900 - i) for i in range(3)
    ] + [
        _make_match(2400, False, 2, 9, 5, 67, 1800 - i) for i in range(3)
    ]

    routes = {
        "/lol-summoner/v1/current-summoner": (200, {"puuid": "p-self", "gameName": "我自己", "tagLine": "1001", "summonerId": 1}),
        "/lol-champ-select/v1/session": (200, {
            "localPlayerCellId": 0,
            "myTeam": [
                {"cellId": 0, "puuid": "p-self"},
                {"cellId": 1, "puuid": "p-bad"},
                {"cellId": 2, "puuid": "p-cross"},
                {"cellId": 3, "puuid": "p-avoid"},
            ],
        }),
        "/lol-summoner/v2/summoners/puuid/p-bad": (200, {"puuid": "p-bad", "gameName": "连败哥", "tagLine": "2222"}),
        "/lol-summoner/v2/summoners/puuid/p-cross": (200, {"puuid": "p-cross", "gameName": "跨区路人", "tagLine": "3333"}),
        "/lol-summoner/v2/summoners/puuid/p-avoid": (200, {"puuid": "p-avoid", "gameName": "上局挂机男", "tagLine": "4444"}),
        "/lol-match-history/v1/products/lol/p-self/matches": (200, {"games": {"games": self_games}}),
        "/lol-match-history/v1/products/lol/p-bad/matches": (200, {"games": {"games": bad_mate_games}}),
        "/lol-match-history/v1/products/lol/p-cross/matches": (403, {"error": "hidden"}),
        "/lol-match-history/v1/products/lol/p-avoid/matches": (404, {"error": "not_found"}),
    }

    class _MockLCU(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):  # noqa: N802
            seen_methods.append("GET")
            if self.headers.get("Authorization") != expected_auth:
                self.send_response(401)
                self.end_headers()
                return
            path = self.path.split("?", 1)[0]
            code, payload = routes.get(path, (404, {}))
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockLCU)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        lf = tmp_path / "lockfile"
        lf.write_text(f"LeagueClient:9999:{port}:test-token-987:http", encoding="utf-8")
        monkeypatch.setenv("ARAMHEX_LCU_LOCKFILE", str(lf))

        eng = Engine(Settings(check_data_updates=False), home=tmp_path)
        eng.set_hero("103")
        # 模拟上一局已经把「上局挂机男#4444」拉黑避坑并记录了 2 场同队负
        eng.set_teammate_tag("上局挂机男#4444", "避坑")
        eng.set_teammate_note("上局挂机男#4444", "开局挂机")
        eng._notebook().record_match_result(["上局挂机男#4444"], won=False)
        eng._notebook().record_match_result(["上局挂机男#4444"], won=False)

        # 1) 读取自己的海克斯大乱斗近期胜率
        me = eng.sync_lcu_self(force=True)
        assert me is not None and me["riot_id"] == "我自己#1001"
        assert me["summary"]["games"] == 10 and me["summary"]["win_rate"] == 0.6
        assert me["summary"]["queue_label"] == "海斗"

        # 2) 进入选人：拉取同队 3 名队友（不含自己）并触发避坑/低胜率秒退预警
        eng._set(phase="client", champ_select={"team": [], "bench": [], "mine": "103"})
        mates = eng.sync_lcu_champ_select_teammates(force=True)
        assert mates is not None and len(mates) == 3
        by_name = {m["raw_name"]: m for m in mates}
        assert by_name["连败哥#2222"]["summary"]["win_rate"] == 0.3
        assert by_name["连败哥#2222"]["summary"]["streak"] == -4
        assert by_name["连败哥#2222"]["alert"]["dodge_recommended"] is True
        # 跨区 403 队友优雅降级不报错
        assert by_name["跨区路人#3333"]["summary"] is None
        # 拉黑避坑重逢排最前且带备注与同队战绩
        assert by_name["上局挂机男#4444"]["alert"]["badge"] == "🚨 避坑重逢"
        assert "开局挂机" in by_name["上局挂机男#4444"]["alert"]["reason"]
        assert "同队0胜2负" in by_name["上局挂机男#4444"]["alert"]["reason"]

        banner = teammate_profile.dodge_banner_text(mates)
        assert banner.startswith("🚨 避坑预警") and "上局挂机男#4444" in banner and "秒退" in banner

        # 3) 仅发出了 GET 请求
        assert seen_methods and set(seen_methods) == {"GET"}

        # 4) ChampSelectLayer 绘制红色避坑预警横幅 + ControlPanel 展示我的战绩与一键避坑按钮
        layer = ChampSelectLayer()
        panel = ControlPanel(eng)
        try:
            layer.resize(1280, 720)
            layer.cs = eng.snapshot()["champ_select"]
            img = QImage(1280, 720, QImage.Format_ARGB32)
            img.fill(0)
            layer.render(img)

            panel.expanded = True
            panel.update_from(eng.snapshot())
            assert "🚨 避坑/秒退预警" in panel.mate_label.text()
            assert "上局挂机男#4444" in panel.mate_label.text()
            assert "我的战绩(我自己#1001)" in panel.info.text()

            # 模拟进入对局后仍可一键登记本局胜负并累计同队胜率
            eng._set(phase="ingame", champ_select=None)
            assert eng.record_match_outcome(False) == 3
            assert eng._notebook().get("连败哥#2222")["coop_losses"] == 1
        finally:
            layer.cs = None
            layer.close()
            layer.deleteLater()
            panel.close()
            panel.deleteLater()
            eng.stop()
            app.processEvents()
            with window._drawn_lock:
                window._drawn.pop("ChampSelectLayer", None)
    finally:
        server.shutdown()
        server.server_close()


def test_parse_ux_cmdline_extracts_port_and_token_safely():
    cmd = (
        '"E:\\WeGameApps\\英雄联盟\\LeagueClient\\LeagueClientUx.exe" '
        '"--remoting-auth-token=CnSecret_Abc-123" "--app-port=58123" "--rso_platform_id=HN1"'
    )
    info = lcu_readonly.parse_ux_cmdline(cmd, pid=24680)
    assert info is not None
    assert info.process_name == "LeagueClientUx"
    assert info.pid == 24680
    assert info.port == 58123
    assert info.password == "CnSecret_Abc-123"
    assert info.path is None
    assert "CnSecret_Abc-123" not in repr(info)
    assert lcu_readonly.parse_ux_cmdline("--app-port=58123") is None
    assert lcu_readonly.parse_ux_cmdline("--app-port=99999 --remoting-auth-token=abc") is None
