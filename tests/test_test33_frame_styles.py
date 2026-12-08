"""test.33 回归测试：英雄联盟主题选取框预设（默认棱彩圣殿）与低配动效守卫。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


def test_frame_style_setting_default_and_persistence(tmp_path):
    from lolhex.config import Settings

    cfg = tmp_path / "config.json"
    s = Settings.load(cfg)
    assert s.frame_style == "prismatic"

    s.set_by_user("frame_style", "hextech")
    assert s.save(cfg) is True
    reloaded = Settings.load(cfg)
    assert reloaded.frame_style == "hextech"

    # 非法值自动回退默认棱彩圣殿
    cfg.write_text(json.dumps({"frame_style": "invalid_style"}), encoding="utf-8")
    fallback = Settings.load(cfg)
    assert fallback.frame_style == "prismatic"


@pytest.mark.parametrize("style", ["prismatic", "hextech", "freljord", "tactical", "classic"])
def test_shop_frame_never_occludes_icon_center_and_draws_border(style):
    """所有预设绘制商店装备框时，装备图标中心必须 100% 透明（零遮挡 ItemIconBank OCR），外围边框有像素输出。"""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from lolhex.ui import frame_styles

    _ = QApplication.instance() or QApplication([])
    img = QImage(160, 160, QImage.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    frame = QRect(48, 48, 64, 64)
    frame_styles.paint_shop_slot_frame(
        p,
        frame,
        QColor(74, 222, 128),
        style=style,
        hot=True,
        iridescent=True,
        owned=False,
        phase=0.35,
        animated=True,
    )
    tag = QRect(42, 118, 76, 20)
    frame_styles.paint_shop_tag_pill(
        p,
        tag,
        QColor(74, 222, 128),
        style=style,
        alpha=220,
        hot=True,
        owned=False,
        phase=0.35,
        animated=True,
    )
    p.end()

    # 图标内部中心区域（向内缩 10px，留出安全识别窗）必须完全透明
    for y in range(frame.top() + 10, frame.bottom() - 10):
        for x in range(frame.left() + 10, frame.right() - 10):
            assert img.pixelColor(x, y).alpha() == 0, f"{style} 污染了图标中心像素 ({x}, {y})"

    # 边框外围与底部标签必须有实际绘制像素
    border_hits = 0
    for y in range(frame.top() - 8, frame.bottom() + 9):
        for x in range(frame.left() - 8, frame.right() + 9):
            if frame.top() + 10 <= y < frame.bottom() - 10 and frame.left() + 10 <= x < frame.right() - 10:
                continue
            if img.pixelColor(x, y).alpha() > 20:
                border_hits += 1
    assert border_hits > 60, f"{style} 边框未画出足够像素 ({border_hits})"
    assert img.pixelColor(tag.center().x(), tag.center().y()).alpha() > 150


@pytest.mark.parametrize("style", ["prismatic", "hextech", "freljord", "tactical", "classic"])
@pytest.mark.parametrize("verdict", ["best", "ok", "reroll"])
def test_augment_badge_all_presets_render_cleanly(style, verdict):
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from lolhex.ui import frame_styles

    _ = QApplication.instance() or QApplication([])
    img = QImage(240, 120, QImage.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    rect = QRect(30, 24, 180, 68)
    col = QColor(95, 211, 141) if verdict == "best" else (QColor(98, 168, 255) if verdict == "ok" else QColor(255, 122, 107))
    frame_styles.paint_augment_badge(
        p,
        rect,
        col,
        style=style,
        verdict=verdict,
        alpha=226,
        phase=0.25,
        animated=True,
    )
    p.end()
    assert img.pixelColor(rect.center().x(), rect.center().y()).alpha() > 160


def test_overlay_animation_timers_respect_visibility_low_power_and_classic():
    from PySide6.QtWidgets import QApplication
    from lolhex.ui.overlay import BadgeLayer, ShopLayer
    from lolhex.vision import window as win

    app = QApplication.instance() or QApplication([])
    game = win.Rect(0, 0, 1920, 1080)

    shop = ShopLayer()
    base_shop = {
        "settings": {"shop_overlay": True, "frame_style": "prismatic", "low_power_mode": False},
        "shop": {
            "open": True,
            "build_stage": "core",
            "slots": [{"item_id": "6610", "box": [100, 100, 148, 148], "is_next": True, "order": 1}],
        },
    }
    shop.update_from(base_shop, game, 0)
    app.processEvents()
    assert shop.frame_style == "prismatic"
    assert shop._anim_timer.isActive() is True

    # 低配省电模式立即停掉动效定时器
    low_shop = {**base_shop, "settings": {**base_shop["settings"], "low_power_mode": True}}
    shop.update_from(low_shop, game, 0)
    assert shop._anim_timer.isActive() is False

    # 极简经典风格也停掉动效定时器
    classic_shop = {**base_shop, "settings": {**base_shop["settings"], "frame_style": "classic", "low_power_mode": False}}
    shop.update_from(classic_shop, game, 0)
    assert shop._anim_timer.isActive() is False

    # 恢复棱彩并隐藏后自动停掉
    shop.update_from(base_shop, game, 0)
    assert shop._anim_timer.isActive() is True
    shop.hide()
    assert shop._anim_timer.isActive() is False
    shop.close()

    # BadgeLayer 同理
    badge = BadgeLayer()
    base_badge = {
        "settings": {"badge_position": "top", "frame_style": "prismatic", "low_power_mode": False},
        "offer": {"boxes": [[500, 400, 760, 444]], "padded": True},
        "evaluation": {"slots": [{"index": 0, "verdict": "best", "score": 3.2}]},
    }
    badge.update_from(base_badge, game, 0)
    app.processEvents()
    assert badge._anim_timer.isActive() is True

    badge.update_from({**base_badge, "settings": {**base_badge["settings"], "low_power_mode": True}}, game, 0)
    assert badge._anim_timer.isActive() is False

    badge.update_from(base_badge, game, 0)
    assert badge._anim_timer.isActive() is True
    badge.hide()
    assert badge._anim_timer.isActive() is False
    badge.close()
    app.processEvents()


def test_mainwindow_frame_style_selector_defaults_to_prismatic_and_persists(store, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from lolhex.config import Settings
    from lolhex.engine import Engine
    from lolhex.ui.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    cfg = tmp_path / "config.json"
    settings = Settings.load(cfg)
    eng = Engine(settings, home=tmp_path, store=store)
    overlay_stub = SimpleNamespace(
        set_visible=lambda *a: None,
        panel=SimpleNamespace(corner="top-right", set_pinned_panel=lambda *a: None, set_pinned_ball=lambda *a: None),
        refresh=lambda *a: None,
    )
    w = MainWindow(eng, overlay_stub)
    assert w.set_frame_style.currentData() == "prismatic"
    assert eng.snapshot()["settings"]["frame_style"] == "prismatic"

    idx = w.set_frame_style.findData("freljord")
    assert idx >= 0
    w.set_frame_style.setCurrentIndex(idx)
    app.processEvents()
    assert settings.frame_style == "freljord"
    assert Settings.load(cfg).frame_style == "freljord"
    w.close()
    app.processEvents()
