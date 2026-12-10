"""test.36 回归测试：三选一版本说明自动折行不撑宽、选卡鼠标防漂移冻结、Tab 3×2 海克斯图标双重巩固校正与 2999 修复。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import cv2
import numpy as np


def test_badge_layer_wraps_long_patch_note_without_widening_card(tmp_path):
    """长版本说明（如 26.24 将他们放倒倒倒）必须严格对齐三选一卡片宽度并向上折行，绝不横向撑出卡片外。"""
    from PySide6.QtWidgets import QApplication
    from lolhex import recommend
    from lolhex.data.public import PublicStore
    from lolhex.ui.overlay import BadgeLayer

    _ = QApplication.instance() or QApplication([])
    store = PublicStore(tmp_path, check_updates=False)
    ev = recommend.evaluate(store, "55", ["1055", "3039", "3116"])
    layer = BadgeLayer()
    boxes = [[440, 420, 750, 470], [810, 420, 1120, 470], [1180, 420, 1490, 470]]
    snap = {"settings": {"badge_position": "top"}, "offer": {"boxes": boxes, "padded": True}, "evaluation": ev}
    rows = layer._badge_layout(snap)
    by_idx = {r[0]["index"]: r for r in rows}

    # 第三张卡（将他们放倒倒倒）宽度必须与前两张卡（box 宽 310px）保持严格一致，绝不横向溢出
    rect2 = by_idx[2][4]
    lines2 = by_idx[2][3]
    assert rect2.width() <= 312, f"版本说明撑宽了三选一框：{rect2.width()}px"
    assert any("26.24 削弱" in ln and "数据延迟" in ln for ln in lines2)
    assert any(ln.startswith("↳ ") for ln in lines2), "长改动明细应折行显示在第二行"
    layer.close()


def test_offer_pick_freezes_cursor_on_first_miss_and_ignores_reroll_button(tmp_path, monkeypatch):
    """复现 20261210 精怪魔法→歌利亚巨人 误记：点击列 0 后鼠标移向右侧商店（经过列 2），冻结机制必须准确记下精怪魔法。"""
    from lolhex.config import Settings
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine
    from lolhex.vision import window as win

    store = PublicStore(tmp_path, check_updates=False)
    eng = Engine(Settings(check_data_updates=False), home=tmp_path, store=store)
    eng.set_hero("55")
    eng._set(phase="ingame")

    # 3 张卡的标题框（3840x2160 实机比例：列0 精怪魔法 1194, 列1 瞄准镜 1115, 列2 歌利亚巨人 1041）
    boxes = [
        (880, 840, 1500, 940),
        (1620, 840, 2240, 940),
        (2360, 840, 2980, 940),
    ]
    prev_offer = {"slots": ["1194", "1115", "1041"], "boxes": boxes}

    # 1. 卡片底部的「重随 C 按钮」（y ≈ 1500，超出卡片正文下沿）不应触发选卡列采样
    assert eng._infer_offer_cursor_col(boxes, (2670, 1500)) is None

    # 2. 卡片仍可见时鼠标点击列 0（精怪魔法，x=1190, y=960）
    monkeypatch.setattr(win, "cursor_pos", lambda: (1190, 960))
    assert eng._sample_offer_cursor(boxes) == 0

    # 3. miss=1（卡片刚消失 <50ms）立即冻结鼠标列；之后 1.1s 内鼠标漂移到右侧列 2（歌利亚巨人）
    eng._freeze_offer_cursor()
    monkeypatch.setattr(win, "cursor_pos", lambda: (2670, 960))
    # 冻结期间再次采样也不能被漂移坐标覆盖
    assert eng._sample_offer_cursor(boxes) == 0

    # 4. miss=3 关闭三选一，_record_offer_pick 必须记录精怪魔法(1194)，绝不是歌利亚巨人(1041)
    picked = eng._record_offer_pick(prev_offer)
    assert picked == "1194"
    assert eng.state["picked_augments"] == ["1194"]
    assert len(eng.state["offer_history"]) == 1
    assert set(eng.state["offer_history"][0]["candidates"]) == {"1194", "1115", "1041"}


def test_tab_scoreboard_augment_double_confirm_corrects_goliath_to_fey_magic(tmp_path):
    """双重巩固机制：即使自动记录错记为歌利亚巨人(1041)导致误推心之钢，Tab 3×2 海克斯图标扫描会精准纠正为精怪魔法(1194)。"""
    from lolhex.config import Settings
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine
    from lolhex.vision import scoreboard, shop

    store = PublicStore(tmp_path, check_updates=False)
    eng = Engine(Settings(check_data_updates=False), home=tmp_path, store=store)
    eng.set_hero("55")  # 卡特琳娜
    eng._set(phase="ingame")

    # 模拟第 1–3 轮历史，且第 3 轮被错记成歌利亚巨人(1041)（实际选的是精怪魔法 1194）
    eng.state["picked_augments"] = ["3078", "1333", "1041"]
    eng.state["offer_history"] = [
        {"candidates": ["3081", "3078", "1012"], "picked": "3078", "confirmed": False},
        {"candidates": ["1333", "2053", "1045"], "picked": "1333", "confirmed": False},
        {"candidates": ["1194", "1115", "1041"], "picked": "1041", "confirmed": False},
    ]

    # 合成一张 1920×1080 Tab 记分板截图：在玩家第 0 行左侧 3×2 格放入真实图标 3078、1333、1194
    raw_icons = json.loads(Path("lolhex/data/augment_icons.json").read_text(encoding="utf-8"))["icons"]
    frame = np.full((1080, 1920, 3), (18, 12, 8), dtype=np.uint8)
    for slot_idx, aid in enumerate(("3078", "1333", "1194")):
        box = scoreboard.DEFAULT_LAYOUT.left_augments[0][slot_idx]
        x0, y0, x1, y1 = shop.resolve_box(box, 1920, 1080, anchor="center")
        arr = np.frombuffer(base64.b64decode(raw_icons[aid]), np.uint8)
        ic = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
        if ic.ndim == 3 and ic.shape[2] == 4:
            a = ic[:, :, 3:4].astype(np.float32) / 255.0
            bg = np.array([28.0, 18.0, 10.0], dtype=np.float32)
            ic = (ic[:, :, :3].astype(np.float32) * a + bg * (1.0 - a)).astype(np.uint8)
        resized = cv2.resize(ic, (x1 - x0 - 4, y1 - y0 - 4), interpolation=cv2.INTER_AREA)
        frame[y0 + 2 : y1 - 2, x0 + 2 : x1 - 2] = resized

    bank = scoreboard.AugmentIconBank.load_bundled()
    confirmed = scoreboard.read_my_augments(
        frame,
        ally_side="left",
        my_row_idx=0,
        aug_bank=bank,
        offer_history=eng.state["offer_history"],
    )
    confirmed_ids = [x["augment_id"] for x in confirmed]
    assert confirmed_ids == ["3078", "1333", "1194"]

    # 双重巩固自动校正：把 1041(歌利亚巨人) 修正为 1194(精怪魔法)，不再误推心之钢(3084)
    changed = eng.reconcile_picked_augments(confirmed_ids, source="tab_scoreboard")
    assert changed is True
    assert eng.state["picked_augments"] == ["3078", "1333", "1194"]
    assert all(h["confirmed"] for h in eng.state["offer_history"])
    rec = eng.shop_recommendations("55")
    aug_syn_ids = {str(x.get("item_id")) for x in ((rec or {}).get("augment_synergies") or ())}
    assert "3084" not in aug_syn_ids, "修正掉歌利亚巨人后不得继续误推心之钢"


def test_live_client_reader_initializes_without_timeout_kwarg_error(tmp_path):
    """修复 aramhex.log 中 2999 轮询因 timeout_s 参数名错误导致 TypeError 的 Bug。"""
    from lolhex.config import Settings
    from lolhex.data.public import PublicStore
    from lolhex.engine import Engine

    store = PublicStore(tmp_path, check_updates=False)
    eng = Engine(Settings(check_data_updates=False), home=tmp_path, store=store)
    reader = eng._live_reader()
    assert reader.timeout == 0.6
