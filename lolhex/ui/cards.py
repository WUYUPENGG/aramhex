"""主界面组件化卡片模块（Oil UI「海克斯精密仪」原生 PySide6 组件）。

彻底替代原版单 QLabel 纯文本排版，直接把英雄头像、核心三件路线、商店单件选取率/已购进度、
敌方 5 人阵容分析与规则抗性建议、选人队友 ID 与海克斯分阶榜单以交互式卡片呈现在桌面端。
所有图标优先读本地缓存，缺失时秒级回退内置离线图标库（hero_icons.json / item_icons.json）。
"""

from __future__ import annotations

import base64
from functools import lru_cache
from html import escape
import webbrowser

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import teammate_profile
from ..data.icons import bundled_icons
from ..vision import portraits
from . import theme
from .herosearch import hero_completer

RARITY_CN = {"prismatic": "棱彩", "gold": "黄金", "silver": "白银"}
ROLE_FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("mage", "法师"),
    ("marksman", "射手"),
    ("assassin", "刺客"),
    ("fighter", "战士"),
    ("tank", "坦克"),
    ("support", "辅助"),
)
GRADE_COLORS = {"S": "#D97706", "A": "#16A34A", "B": "#2563EB", "C": "#6B7280", "D": "#DC2626"}

# 敌方阵容一键体验预设（真实英雄 ID，便于对局外随时预览规则抗性推荐）
ENEMY_PRESETS: tuple[tuple[str, list[str]], ...] = (
    ("多法伤", ["99", "63", "134", "1", "516"]),
    ("多物理", ["51", "222", "238", "157", "54"]),
    ("多坦克", ["516", "54", "31", "36", "89"]),
    ("多回血", ["16", "266", "36", "50", "141"]),
)


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _clear_layout(lay) -> None:
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.hide()
            w.deleteLater()
        elif it.layout() is not None:
            _clear_layout(it.layout())


def _round_pixmap(src: QPixmap, size: int, radius: int = 8) -> QPixmap:
    if src.isNull():
        return QPixmap()
    scaled = src.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    cropped = scaled.copy(x, y, size, size)
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


@lru_cache(maxsize=512)
def _bundled_hero_bytes(alias: str) -> bytes | None:
    if not alias:
        return None
    icons = portraits.hero_icons()
    return icons.get(alias) or icons.get(alias.lower())


@lru_cache(maxsize=1024)
def _bundled_item_bytes(kind: str, key: str) -> bytes | None:
    if not key:
        return None
    bucket = bundled_icons().get(kind) or {}
    b64 = bucket.get(str(key))
    if not b64:
        return None
    try:
        return base64.b64decode(b64)
    except (ValueError, TypeError):
        return None


def hero_pixmap(store, icons, hid: str | None, size: int = 44, radius: int = 10) -> QPixmap:
    if not hid:
        return QPixmap()
    hero = (getattr(store, "heroes", None) or {}).get(str(hid)) or {}
    alias = str(hero.get("alias") or "")
    pm = QPixmap()
    if alias:
        raw = _bundled_hero_bytes(alias)
        if raw:
            pm.loadFromData(raw)
    if pm.isNull() and icons is not None:
        path = icons.local("hero", str(hid), hero.get("icon"))
        if path:
            pm = QPixmap(path)
    return _round_pixmap(pm, size, radius) if not pm.isNull() else QPixmap()


def item_pixmap(icons, item_id: str | None, icon_url: str | None = None, size: int = 36, radius: int = 8) -> QPixmap:
    if not item_id:
        return QPixmap()
    pm = QPixmap()
    raw = _bundled_item_bytes("item", str(item_id))
    if raw:
        pm.loadFromData(raw)
    if pm.isNull() and icons is not None:
        path = icons.local("item", str(item_id), icon_url)
        if path:
            pm = QPixmap(path)
    return _round_pixmap(pm, size, radius) if not pm.isNull() else QPixmap()


def spell_pixmap(icons, spell_id: str | None, icon_url: str | None = None, size: int = 28, radius: int = 6) -> QPixmap:
    if not spell_id:
        return QPixmap()
    pm = QPixmap()
    raw = _bundled_item_bytes("spell", str(spell_id))
    if raw:
        pm.loadFromData(raw)
    if pm.isNull() and icons is not None:
        path = icons.local("spell", str(spell_id), icon_url)
        if path:
            pm = QPixmap(path)
    return _round_pixmap(pm, size, radius) if not pm.isNull() else QPixmap()


@lru_cache(maxsize=24)
def _augment_placeholder(rarity: str, size: int, radius: int) -> QPixmap:
    """海克斯图标下载前或离线时的棱彩/黄金/白银精致六角徽章占位图。"""
    palettes = {
        "prismatic": (QColor("#7C3AED"), QColor("#06B6D4"), QColor("#F5D0FE")),
        "gold": (QColor("#B45309"), QColor("#F59E0B"), QColor("#FEF3C7")),
        "silver": (QColor("#475569"), QColor("#94A3B8"), QColor("#F1F5F9")),
    }
    c0, c1, star = palettes.get(rarity, palettes["silver"])
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, c0)
    grad.setColorAt(1.0, c1)
    path = QPainterPath()
    path.addRoundedRect(1, 1, size - 2, size - 2, radius, radius)
    p.fillPath(path, QBrush(grad))
    p.setPen(QPen(star, 1.2))
    cx, cy, r = size / 2.0, size / 2.0, size * 0.27
    diamond = QPolygonF([
        QPointF(cx, cy - r),
        QPointF(cx + r, cy),
        QPointF(cx, cy + r),
        QPointF(cx - r, cy),
    ])
    p.setBrush(QBrush(star))
    p.drawPolygon(diamond)
    p.end()
    return out


@lru_cache(maxsize=1)
def _bundled_augment_table() -> dict[str, str]:
    import json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "data" / "augment_icons.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8")).get("icons") or {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=512)
def _bundled_augment_bytes(aug_id: str) -> bytes | None:
    if not aug_id:
        return None
    b64 = _bundled_augment_table().get(str(aug_id))
    if not b64:
        return None
    try:
        return base64.b64decode(b64)
    except (ValueError, TypeError):
        return None


def _colorize_augment_glyph(pm: QPixmap, rarity: str, size: int) -> QPixmap:
    """将海克斯白底/浅色透明剪影着色为与游戏内一致的棱彩七彩虹光 / 耀金 / 亮银质感。"""
    scaled = pm.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    colored = QPixmap(scaled.size())
    colored.fill(Qt.transparent)
    p = QPainter(colored)
    p.setRenderHint(QPainter.Antialiasing)
    p.drawPixmap(0, 0, scaled)
    p.setCompositionMode(QPainter.CompositionMode_SourceIn)
    grad = QLinearGradient(0, 0, scaled.width(), scaled.height())
    if rarity == "prismatic":
        # 还原游戏内棱彩海克斯的珍珠白→冰青→粉紫→淡金虹彩渐变
        grad.setColorAt(0.00, QColor("#F8FAFF"))
        grad.setColorAt(0.28, QColor("#7CE8FF"))
        grad.setColorAt(0.62, QColor("#E08CFF"))
        grad.setColorAt(0.85, QColor("#FFB4E6"))
        grad.setColorAt(1.00, QColor("#FFE799"))
    elif rarity == "gold":
        # 还原游戏内黄金海克斯的亮金渐变
        grad.setColorAt(0.00, QColor("#FFF7CC"))
        grad.setColorAt(0.45, QColor("#F6C445"))
        grad.setColorAt(1.00, QColor("#D08917"))
    else:
        # 还原游戏内白银海克斯的冷银白渐变
        grad.setColorAt(0.00, QColor("#FFFFFF"))
        grad.setColorAt(0.55, QColor("#CBD5E1"))
        grad.setColorAt(1.00, QColor("#94A3B8"))
    p.fillRect(colored.rect(), QBrush(grad))
    p.end()
    return colored


def augment_pixmap(icons, aug_id: str | None, icon_url: str | None = None, rarity: str = "gold", size: int = 34, radius: int = 8) -> QPixmap:
    """加载海克斯真实图标，按游戏内一致的「深黑曜石底 + 棱彩/黄金/白银发光图标与外框」绘制。"""
    pm = QPixmap()
    if aug_id:
        raw = _bundled_augment_bytes(str(aug_id))
        if raw:
            pm.loadFromData(raw)
    if pm.isNull() and aug_id and icons is not None:
        path = icons.local("augment", str(aug_id), icon_url)
        if path:
            pm = QPixmap(path)
    rar = rarity or "silver"
    if not pm.isNull():
        base = QPixmap(size, size)
        base.fill(Qt.transparent)
        # 与游戏内三选一卡片一致的深墨黑底板 + 稀有度亮边框
        rim_map = {
            "prismatic": (QColor("#0F131C"), QColor("#C084FC"), QColor("#67E8F9")),
            "gold": (QColor("#14120C"), QColor("#F5C242"), QColor("#B46B0E")),
            "silver": (QColor("#11161F"), QColor("#CBD5E1"), QColor("#64748B")),
        }
        bg_col, r0, r1 = rim_map.get(rar, rim_map["silver"])
        p = QPainter(base)
        p.setRenderHint(QPainter.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(0.5, 0.5, size - 1.0, size - 1.0, radius, radius)
        p.fillPath(clip, QBrush(bg_col))
        pad = max(3, size // 8)
        glyph = _colorize_augment_glyph(pm, rar, size - pad * 2)
        p.drawPixmap((size - glyph.width()) // 2, (size - glyph.height()) // 2, glyph)
        rim_grad = QLinearGradient(0, 0, size, size)
        rim_grad.setColorAt(0.0, r0)
        rim_grad.setColorAt(1.0, r1)
        p.setPen(QPen(QBrush(rim_grad), 1.6))
        p.drawPath(clip)
        p.end()
        return base
    return _augment_placeholder(rar, size, radius)


def _icon_label(pm: QPixmap, size: int, fallback: str = "", tooltip: str = "") -> QLabel:
    lab = QLabel()
    lab.setFixedSize(size, size)
    lab.setAlignment(Qt.AlignCenter)
    if not pm.isNull():
        lab.setPixmap(pm)
    else:
        lab.setText(fallback[:2] or "?")
        theme.mark(lab, chip="muted")
    if tooltip:
        lab.setToolTip(tooltip)
    return lab


def _frame(name: str = "card", **props) -> QFrame:
    f = QFrame()
    f.setObjectName(name)
    if props:
        theme.mark(f, **props)
    return f


def _chip(text: str, kind: str = "muted") -> QLabel:
    lab = QLabel(text)
    lab.setAlignment(Qt.AlignCenter)
    theme.mark(lab, chip=kind)
    return lab


class _ClickableTile(QFrame):
    clicked = Signal()

    def __init__(self, name: str = "itemTile", **props):
        super().__init__()
        self.setObjectName(name)
        self.setCursor(Qt.PointingHandCursor)
        if props:
            theme.mark(self, **props)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(ev)


class BuildsBoard(QWidget):
    """「出装与加点」页的组件化卡片面板。

    - 未选英雄：欢迎能力卡片 + 8 个带真实头像的高胜率热门英雄快捷卡；
    - 已选英雄：核心三件路线卡 + 召唤师技能/加点/鞋/出门装卡 + 可点击模拟已购的商店单件推荐网；
    - 常驻下方：敌方 5 人阵容分析与规则抗性建议卡 + 选人队友 ID 卡片（确保新功能随时可见、可体验）。
    """

    hero_picked = Signal(str)
    open_augments = Signal()
    open_ranking = Signal()

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._manual_owned: set[str] = set()
        self._enemy_completer_ready = False
        self._enemy_names: dict[str, str] = {}
        self._last_sig = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 2, 6)
        root.setSpacing(12)

        # 1) 动态主区（未选英雄引导 / 已选英雄核心三件 + 技能/鞋/出门装 + 商店单件网）
        self._hero_zone = QWidget()
        self._hero_zone.setObjectName("page")
        self._hero_zone.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self._hero_lay = QVBoxLayout(self._hero_zone)
        self._hero_lay.setContentsMargins(0, 0, 0, 0)
        self._hero_lay.setSpacing(12)
        root.addWidget(self._hero_zone)

        # 2) 常驻：敌方阵容分析 & 抗性建议交互卡
        self.enemy_card = _frame("card")
        ec_lay = QVBoxLayout(self.enemy_card)
        ec_lay.setContentsMargins(14, 12, 14, 12)
        ec_lay.setSpacing(10)

        ec_head = QHBoxLayout()
        ec_head.setSpacing(6)
        ec_title = QLabel("<b style='font-size:14px'>敌方阵容分析与抗性建议</b>")
        ec_title.setTextFormat(Qt.RichText)
        ec_head.addWidget(ec_title)
        ec_head.addWidget(_chip("规则推荐 · 非统计结论", "warn"))
        ec_head.addStretch(1)
        for preset_name, preset_ids in ENEMY_PRESETS:
            b = theme.mark(QPushButton(preset_name), filter=True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, ids=list(preset_ids): self._apply_enemy_preset(ids))
            ec_head.addWidget(b)
        self.btn_clear_enemies = theme.mark(QPushButton("清空"), ghost=True)
        self.btn_clear_enemies.clicked.connect(self._clear_enemies)
        ec_head.addWidget(self.btn_clear_enemies)
        ec_lay.addLayout(ec_head)

        # 敌方 5 槽位 + 快捷搜索添加框
        slots_row = QHBoxLayout()
        slots_row.setSpacing(8)
        self._enemy_slots_lay = QHBoxLayout()
        self._enemy_slots_lay.setSpacing(8)
        slots_row.addLayout(self._enemy_slots_lay)
        slots_row.addStretch(1)
        self.enemy_search = QLineEdit()
        self.enemy_search.setPlaceholderText("+ 添加敌方英雄（回车）")
        self.enemy_search.setFixedWidth(185)
        self.enemy_search.returnPressed.connect(self._add_enemy_from_search)
        slots_row.addWidget(self.enemy_search)
        ec_lay.addLayout(slots_row)

        self._enemy_summary = QLabel()
        self._enemy_summary.setTextFormat(Qt.RichText)
        self._enemy_summary.setWordWrap(True)
        ec_lay.addWidget(self._enemy_summary)

        self._enemy_rules_box = QWidget()
        self._enemy_rules_box.setObjectName("page")
        self._enemy_rules_lay = QHBoxLayout(self._enemy_rules_box)
        self._enemy_rules_lay.setContentsMargins(0, 0, 0, 0)
        self._enemy_rules_lay.setSpacing(8)
        ec_lay.addWidget(self._enemy_rules_box)
        root.addWidget(self.enemy_card)

        # 3) 常驻：选人队友名片卡（独立名片 + 单人/全队复制 + 快捷本机标签 + 一键查战绩 + 可选外部摘要）
        self.mates_card = _frame("card")
        mc_lay = QVBoxLayout(self.mates_card)
        mc_lay.setContentsMargins(14, 10, 14, 10)
        mc_lay.setSpacing(8)
        mc_head = QHBoxLayout()
        mc_head.setSpacing(8)
        mc_head.addWidget(QLabel("<b style='font-size:14px'>选人队友名片与近况标签</b>"))
        self._mates_status_chip = _chip("待机 · 进选人自动扫描", "muted")
        mc_head.addWidget(self._mates_status_chip)
        mc_head.addStretch(1)
        self.btn_mates_cfg = theme.mark(QPushButton("战绩源"), ghost=True)
        self.btn_mates_cfg.setToolTip("可选：配置自定义外部战绩摘要接口与本机凭证（默认关闭，不上传队友 ID）")
        self.btn_mates_cfg.clicked.connect(self._open_teammate_source_dialog)
        self.btn_mates_fetch = theme.mark(QPushButton("手动查战绩"), pill=True)
        self.btn_mates_fetch.setToolTip("使用本机已保存的外部战绩源与凭证手动拉取当前队友近期胜率与常用英雄")
        self.btn_mates_fetch.clicked.connect(self._manual_fetch_mates)
        self.btn_mates_rescan = theme.mark(QPushButton("重扫"), ghost=True)
        self.btn_mates_rescan.clicked.connect(self.engine.rescan_teammates)
        self.btn_mates_copy = theme.mark(QPushButton("复制全部 ID"), pill=True)
        self.btn_mates_copy.clicked.connect(self._copy_mates)
        mc_head.addWidget(self.btn_mates_cfg)
        mc_head.addWidget(self.btn_mates_fetch)
        mc_head.addWidget(self.btn_mates_rescan)
        mc_head.addWidget(self.btn_mates_copy)
        mc_lay.addLayout(mc_head)
        self.mates_edit = QLineEdit()
        self.mates_edit.setPlaceholderText("进入大乱斗选人后自动读取左下角聊天框队友 ID（支持手动微调后一键复制）")
        mc_lay.addWidget(self.mates_edit)
        self._mates_cards_wrap = QWidget()
        self._mates_cards_wrap.setObjectName("page")
        self._mates_cards_lay = QVBoxLayout(self._mates_cards_wrap)
        self._mates_cards_lay.setContentsMargins(0, 0, 0, 0)
        self._mates_cards_lay.setSpacing(6)
        mc_lay.addWidget(self._mates_cards_wrap)
        self._last_mates_tuple: tuple[str, ...] = ()
        self._last_mates_sig = None
        root.addWidget(self.mates_card)

        root.addStretch(1)

    def _ensure_enemy_completer(self) -> None:
        if self._enemy_completer_ready or not getattr(self.engine.store, "heroes", None):
            return
        comp, self._enemy_names = hero_completer(self.engine.store, self)
        comp.activated.connect(self._add_enemy_text)
        comp.popup().setObjectName("heroPopup")
        self.enemy_search.setCompleter(comp)
        self._enemy_completer_ready = True

    def _add_enemy_text(self, text: str) -> None:
        hid = self._enemy_names.get(text) or self.engine.store.resolve_hero(text)
        self.enemy_search.clear()
        if not hid:
            return
        cur = [h["hero_id"] for h in ((self.engine.snapshot().get("enemies") or {}).get("heroes") or [])]
        if str(hid) not in cur:
            cur = (cur + [str(hid)])[:5]
            self.engine.set_enemies(cur, source="manual")
            self._last_sig = None
            self.refresh_from(self.engine.snapshot())

    def _add_enemy_from_search(self) -> None:
        t = self.enemy_search.text().strip()
        if t:
            self._add_enemy_text(t)

    def _remove_enemy(self, hid: str) -> None:
        cur = [h["hero_id"] for h in ((self.engine.snapshot().get("enemies") or {}).get("heroes") or []) if h["hero_id"] != hid]
        self.engine.set_enemies(cur or None, source="manual")
        self._last_sig = None
        self.refresh_from(self.engine.snapshot())

    def _apply_enemy_preset(self, ids: list[str]) -> None:
        self.engine.set_enemies(ids, source="manual")
        self._last_sig = None
        self.refresh_from(self.engine.snapshot())

    def _clear_enemies(self) -> None:
        self.engine.set_enemies(None)
        self._last_sig = None
        self.refresh_from(self.engine.snapshot())

    def _toggle_owned(self, item_id: str) -> None:
        sid = str(item_id)
        if sid in self._manual_owned:
            self._manual_owned.remove(sid)
        else:
            self._manual_owned.add(sid)
        self._last_sig = None
        self.refresh_from(self.engine.snapshot())

    def _clear_owned(self) -> None:
        self._manual_owned.clear()
        self._last_sig = None
        self.refresh_from(self.engine.snapshot())

    def _copy_mates(self) -> None:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        raw = self.mates_edit.text().strip()
        names = [p.strip() for p in raw.replace("、", ",").replace("，", ",").split(",") if p.strip()]
        if not names:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(names))
        self.btn_mates_copy.setText("已复制")
        QTimer.singleShot(1500, lambda: self.btn_mates_copy.setText("复制全部 ID"))

    def _copy_single_mate(self, raw_name: str, btn: QPushButton | None = None) -> None:
        if not raw_name:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(raw_name)
        if btn is not None:
            btn.setText("已复制")
            QTimer.singleShot(1200, lambda b=btn: b.setText("复制"))

    def _open_mate_lookup(self, raw_name: str, url: str | None = None) -> None:
        self._copy_single_mate(raw_name)
        target = url or teammate_profile.external_lookup_url(raw_name)
        if target:
            webbrowser.open(target)

    def _cycle_mate_tag(self, raw_name: str, current_tag: str | None) -> None:
        tags = teammate_profile.QUICK_TAGS
        if not current_tag or current_tag not in tags:
            nxt = tags[0]
        else:
            idx = tags.index(current_tag)
            nxt = tags[idx + 1] if idx + 1 < len(tags) else None
        if hasattr(self.engine, "set_teammate_tag"):
            self.engine.set_teammate_tag(raw_name, nxt)
        self._last_mates_sig = None
        self.refresh_from(self.engine.snapshot())

    def _open_teammate_source_dialog(self) -> None:
        """方向 B1：由用户手动配置外部战绩摘要接口与本机凭证（仅保存本机 config.json，默认关闭）。"""
        s = getattr(self.engine, "settings", None)
        dlg = QDialog(self)
        dlg.setWindowTitle("外部战绩源与本机凭证设置")
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        note = theme.mark(
            QLabel("默认仅离线记录本机标签与同队次数（方向 A）。如你自建了聚合查询服务或使用外服官方接口，"
                   "可在此手动填写接口地址与可选凭证；凭证仅保存在本机配置文件，不上传、不记录日志。"),
            muted=True,
        )
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addWidget(QLabel("战绩摘要接口 URL（支持 {riot_id} 占位符，留空关闭）"))
        url_edit = QLineEdit(getattr(s, "teammate_api_url", "") or "")
        url_edit.setPlaceholderText("例如：http://127.0.0.1:8090/api/summoner?riot_id={riot_id}")
        lay.addWidget(url_edit)
        lay.addWidget(QLabel("本机鉴权 Token / Key（可选，以 Bearer 请求头发送，密码掩码显示）"))
        tok_edit = QLineEdit(getattr(s, "teammate_api_token", "") or "")
        tok_edit.setEchoMode(QLineEdit.Password)
        tok_edit.setPlaceholderText("留空则不带认证头")
        lay.addWidget(tok_edit)
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Reset | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Save).setText("保存")
        btns.button(QDialogButtonBox.Reset).setText("清空关闭")
        btns.button(QDialogButtonBox.Cancel).setText("取消")

        def _do_clear():
            url_edit.clear()
            tok_edit.clear()

        btns.button(QDialogButtonBox.Reset).clicked.connect(_do_clear)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        if dlg.exec() == QDialog.Accepted and s is not None:
            s.teammate_api_url = url_edit.text().strip()
            s.teammate_api_token = tok_edit.text().strip()
            s.save()
            self._last_mates_sig = None
            self.refresh_from(self.engine.snapshot())

    def _manual_fetch_mates(self) -> None:
        s = getattr(self.engine, "settings", None)
        if not teammate_profile.configured_endpoint(s):
            self._open_teammate_source_dialog()
            if not teammate_profile.configured_endpoint(s):
                return
        if hasattr(self.engine, "refresh_teammate_summaries") and self.engine.refresh_teammate_summaries(force=True):
            self.btn_mates_fetch.setText("查询中…")
            QTimer.singleShot(1500, lambda: self.btn_mates_fetch.setText("手动查战绩"))

    def _render_mates_cards(self, mates: list[dict], *, game_lang: str = "zh_CN", api_configured: bool = False) -> None:
        is_cn = (game_lang or "zh_CN") == "zh_CN"
        sig = (
            theme.current_mode(),
            is_cn,
            api_configured,
            tuple(
                (
                    m.get("raw_name"),
                    bool(m.get("uncertain")),
                    m.get("tag"),
                    int(m.get("met_count") or 0),
                    m.get("summary_text") or teammate_profile.summary_brief_text(m.get("summary")),
                    ((m.get("alert") or {}).get("level"), (m.get("alert") or {}).get("reason")),
                )
                for m in mates
            ),
        )
        if sig == self._last_mates_sig:
            return
        self._last_mates_sig = sig
        _clear_layout(self._mates_cards_lay)
        if not mates:
            hint_txt = (
                "进入选人界面后自动生成每位队友的独立名片：默认支持单人/全队复制与本机跨局标签记忆；"
                + ("已配置外部战绩源，可点右上角「手动查战绩」拉取胜率。" if api_configured else "如需自动拉取胜率，可点右上角「战绩源」手动配置本机凭证与接口。")
            )
            hint = theme.mark(QLabel(hint_txt), muted=True)
            hint.setWordWrap(True)
            self._mates_cards_lay.addWidget(hint)
            return
        alerts = teammate_profile.team_alerts(mates)
        if alerts:
            banner = _frame("ruleCard")
            bl = QHBoxLayout(banner)
            bl.setContentsMargins(10, 7, 10, 7)
            bl.setSpacing(8)
            has_high = any(a.get("level") == "high" for a in alerts)
            bl.addWidget(_chip("⚠ 队友战绩预警" if has_high else "⚠ 队友状态提醒", "bad" if has_high else "warn"))
            details = "；".join(f"<b>{escape(a['raw_name'])}</b>（{escape(a['reason'])}）" for a in alerts[:3])
            msg = QLabel(f"{details} — 建议优先选强势兜底或开团英雄")
            msg.setTextFormat(Qt.RichText)
            msg.setWordWrap(True)
            bl.addWidget(msg, 1)
            self._mates_cards_lay.addWidget(banner)
        for m in mates[:4]:
            raw_name = str(m.get("raw_name") or "")
            alert = m.get("alert") or teammate_profile.risk_alert(m.get("summary"), local_tag=m.get("tag"))
            card = _frame("ruleCard" if alert else "subcard")
            card.setMinimumHeight(44)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(10, 7, 10, 7)
            cl.setSpacing(8)

            info_v = QVBoxLayout()
            info_v.setSpacing(3)
            top_r = QHBoxLayout()
            top_r.setSpacing(6)
            name_lab = QLabel(f"<b>{escape(raw_name)}</b>")
            name_lab.setTextFormat(Qt.RichText)
            top_r.addWidget(name_lab)
            if alert:
                top_r.addWidget(_chip(str(alert.get("badge") or "⚠ 战绩偏低"), str(alert.get("kind") or "warn")))
            if m.get("uncertain"):
                top_r.addWidget(_chip("待核对", "warn"))
            met = int(m.get("met_count") or 0)
            if met >= 2:
                top_r.addWidget(_chip(f"同队 {met} 次", "accent"))
            cur_tag = m.get("tag")
            if cur_tag:
                top_r.addWidget(_chip(cur_tag, m.get("tag_kind") or teammate_profile.TAG_KINDS.get(cur_tag, "muted")))
            summary = m.get("summary")
            if isinstance(summary, dict):
                for t in (summary.get("tags") or ())[:3]:
                    if isinstance(t, dict) and t.get("label"):
                        top_r.addWidget(_chip(str(t["label"]), str(t.get("kind") or "muted")))
            top_r.addStretch(1)
            info_v.addLayout(top_r)

            stxt = m.get("summary_text") or teammate_profile.summary_brief_text(summary)
            if alert and not stxt:
                sub_txt = f"提醒：{alert['reason']}（可复制 ID 去掌盟/WeGame 核实）" if is_cn else f"提醒：{alert['reason']}"
            else:
                default_sub = (
                    "点击「复制」可粘贴到掌盟 / WeGame 查战绩，或点「+ 标记」做本机跨局记忆"
                    if is_cn else
                    "点击右侧「标记」记录本机印象，或点「OP.GG」查询外服战绩"
                )
                sub_txt = stxt or (m.get("note") or default_sub)
            sub_lab = theme.mark(QLabel(sub_txt), secondary=bool(stxt or alert), muted=not bool(stxt or alert))
            sub_lab.setWordWrap(True)
            info_v.addWidget(sub_lab)
            cl.addLayout(info_v, 1)

            btn_tag = theme.mark(QPushButton(f"标记: {cur_tag}" if cur_tag else "+ 标记"), filter=True, active=bool(cur_tag))
            btn_tag.setCursor(Qt.PointingHandCursor)
            btn_tag.setToolTip("循环切换本机快捷标签（稳/大腿 → C位 → 爱玩软辅 → 前排 → 需留意 → 清除），离线保存")
            btn_tag.clicked.connect(lambda _=False, rn=raw_name, tg=cur_tag: self._cycle_mate_tag(rn, tg))
            cl.addWidget(btn_tag)

            btn_cp = theme.mark(QPushButton("复制"), pill=is_cn, ghost=not is_cn)
            btn_cp.setCursor(Qt.PointingHandCursor)
            btn_cp.setToolTip("复制该队友 ID（方便粘贴到掌盟 / WeGame 查询）")
            btn_cp.clicked.connect(lambda _=False, rn=raw_name, b=btn_cp: self._copy_single_mate(rn, b))
            cl.addWidget(btn_cp)

            # 国服默认不显示查不到国服数据的 OP.GG 跳转，外服（en_US / ja_JP）才保留
            if not is_cn:
                btn_web = theme.mark(QPushButton("OP.GG"), pill=True)
                btn_web.setCursor(Qt.PointingHandCursor)
                btn_web.setToolTip("复制该队友 ID 并打开外服 OP.GG 查询页")
                btn_web.clicked.connect(lambda _=False, rn=raw_name, u=m.get("lookup_url"): self._open_mate_lookup(rn, u))
                cl.addWidget(btn_web)

            self._mates_cards_lay.addWidget(card)

    def invalidate(self) -> None:
        self._last_sig = None
        self._last_mates_sig = None

    def refresh_from(self, snap: dict, panel_data: dict | None = None) -> None:
        self._ensure_enemy_completer()
        # 实时更新队友 ID 卡片（独立于英雄缓存键，确保选人阶段实时刷新）
        cs = snap.get("champ_select") or {}
        mates = [m for m in (cs.get("teammates") or []) if m.get("raw_name")]
        m_tuple = tuple(m["raw_name"] for m in mates)
        if m_tuple:
            st = cs.get("teammates_status")
            self._mates_status_chip.setText(f"已识别 {len(m_tuple)} 人" + (" · 已缓存" if st == "cached" else " · 扫描中"))
            self._mates_status_chip.setProperty("chip", "good" if st == "cached" else "accent")
            if m_tuple != self._last_mates_tuple and not self.mates_edit.hasFocus():
                self._last_mates_tuple = m_tuple
                self.mates_edit.setText(", ".join(m_tuple))
            self.btn_mates_copy.setEnabled(True)
        else:
            self._mates_status_chip.setText("待机 · 进选人自动扫描" if snap.get("settings", {}).get("teammate_ocr", True) else "已在设置中关闭")
            self._mates_status_chip.setProperty("chip", "muted")
            self.btn_mates_copy.setEnabled(bool(self.mates_edit.text().strip()))
        if self._mates_status_chip.style():
            self._mates_status_chip.style().unpolish(self._mates_status_chip)
            self._mates_status_chip.style().polish(self._mates_status_chip)
        st_cfg = snap.get("settings") or {}
        api_on = bool(st_cfg.get("teammate_api_configured"))
        self.btn_mates_cfg.setText("战绩源 ✓" if api_on else "战绩源")
        self.btn_mates_fetch.setEnabled(bool(m_tuple) or not api_on)
        self._render_mates_cards(mates, game_lang=st_cfg.get("game_lang", "zh_CN"), api_configured=api_on)
        hid = snap.get("hero_id")
        show_win = snap.get("settings", {}).get("show_winrate", True)
        enemy_rules_on = snap.get("settings", {}).get("enemy_rules", True)
        if panel_data is None and hid:
            panel_data = self.engine.hero_panel(hid)
        enemies = snap.get("enemies")
        enemy_ids = tuple(h["hero_id"] for h in ((enemies or {}).get("heroes") or []))
        inv_confirmed = (snap.get("inventory") or {}).get("confirmed")
        live_owned = tuple(inv_confirmed) if inv_confirmed else tuple((snap.get("shop") or {}).get("owned_items") or ())
        dd = snap.get("data") or {}
        sig = (
            hid,
            (panel_data or {}).get("data_revision"),
            (panel_data or {}).get("official_revision"),
            self.engine.icons.version if getattr(self.engine, "icons", None) else 0,
            dd.get("band_effective"),
            show_win,
            enemy_rules_on,
            enemy_ids,
            live_owned,
            tuple(sorted(self._manual_owned)),
            theme.current_mode(),
            ((panel_data or {}).get("hero_patch_note") or {}).get("badge"),
            ((panel_data or {}).get("hero_patch_note") or {}).get("stats_lag"),
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig

        _clear_layout(self._hero_lay)
        if panel_data and hid:
            self._build_hero_cards(hid, panel_data, show_win, live_owned)
        else:
            self._build_empty_cards()
        self._render_enemy_card(enemies, panel_data, show_win, enemy_rules_on)
        self._hero_zone.adjustSize()
        self._hero_zone.updateGeometry()
        self.updateGeometry()
        self.adjustSize()

    def _build_empty_cards(self) -> None:
        hero_box = _frame("card")
        hl = QVBoxLayout(hero_box)
        hl.setContentsMargins(16, 14, 16, 14)
        hl.setSpacing(10)
        head = QLabel(
            f"<b style='font-size:15px'>开始使用海克斯精密仪</b> "
            f"<span style='color:{theme.MUTED}'>· 选一个英雄立刻预览完整出装、单件选取率、海克斯榜单与敌方抗性规则</span>"
        )
        head.setTextFormat(Qt.RichText)
        head.setWordWrap(True)
        hl.addWidget(head)

        cap_row = QHBoxLayout()
        cap_row.setSpacing(8)
        for title, desc in (
            ("选人自动识别", "英雄胜率评级 + 聊天框队友 ID"),
            ("商店装备框选", "4K/1080p 动态定位 49 格 + 已购"),
            ("敌方抗性规则", "读条识别或下方点选实时计算"),
            ("海克斯三选一", "浮窗毫秒级标注首选与 Δ胜率"),
        ):
            sc = _frame("subcard")
            sl = QVBoxLayout(sc)
            sl.setContentsMargins(10, 8, 10, 8)
            sl.setSpacing(2)
            sl.addWidget(QLabel(f"<b>{title}</b>"))
            dlab = theme.mark(QLabel(desc), muted=True)
            dlab.setWordWrap(True)
            sl.addWidget(dlab)
            cap_row.addWidget(sc, 1)
        hl.addLayout(cap_row)

        if hasattr(self.engine, "search_heroes"):
            top = self.engine.search_heroes("", limit=8)
            if top:
                sub_row = QHBoxLayout()
                sub_row.addWidget(theme.mark(QLabel("当前版本高胜率热门英雄（点击立即进入详情）"), muted=True))
                sub_row.addStretch(1)
                btn_all = theme.mark(QPushButton("查看全部 173 英雄排行 →"), pill=True)
                btn_all.setCursor(Qt.PointingHandCursor)
                btn_all.clicked.connect(self.open_ranking.emit)
                sub_row.addWidget(btn_all)
                hl.addLayout(sub_row)
                grid = QGridLayout()
                grid.setSpacing(8)
                for idx, h in enumerate(top[:8]):
                    pm = hero_pixmap(self.engine.store, self.engine.icons, h["id"], size=34, radius=8)
                    grade = f"[{h['grade']}] " if h.get("grade") else ""
                    w_txt = f"  {_pct(h.get('win'))}" if h.get("win") is not None else ""
                    btn = theme.mark(QPushButton(f"{grade}{h['name']}{w_txt}"), heroTile=True)
                    if not pm.isNull():
                        btn.setIcon(QIcon(pm))
                        btn.setIconSize(pm.size())
                    btn.setCursor(Qt.PointingHandCursor)
                    btn.clicked.connect(lambda _=False, cid=h["id"]: self.hero_picked.emit(str(cid)))
                    grid.addWidget(btn, idx // 4, idx % 4)
                hl.addLayout(grid)
        self._hero_lay.addWidget(hero_box)

    def _build_hero_cards(self, hid: str, d: dict, show_win: bool, live_owned: tuple[str, ...]) -> None:
        merged_owned = list(dict.fromkeys(list(live_owned) + sorted(self._manual_owned)))
        rec = self.engine.shop_recommendations(hid, owned_items=merged_owned) if hasattr(self.engine, "shop_recommendations") else None
        next_id = (rec or {}).get("next_recommended_id")
        owned_set = set(merged_owned)

        # ---- Row 0（可选）：当前英雄海克斯大乱斗专属版本平衡修正提醒 ----
        hpn = d.get("hero_patch_note")
        if isinstance(hpn, dict) and hpn.get("badge"):
            p_card = _frame("notice")
            pl = QVBoxLayout(p_card)
            pl.setContentsMargins(12, 8, 12, 8)
            pl.setSpacing(4)
            p_head = QHBoxLayout()
            p_head.setSpacing(6)
            p_dir = str(hpn.get("direction") or "adjust")
            p_kind = {"nerf": "bad", "buff": "good", "new": "prism"}.get(p_dir, "warn")
            p_head.addWidget(_chip(f"海斗专属 · {hpn['badge']}", p_kind))
            p_head.addWidget(QLabel(f"<b>{escape(str(hpn.get('name') or ''))}</b> 版本平衡改动"))
            if hpn.get("stats_lag"):
                p_head.addWidget(_chip("数据同步有延迟", "warn"))
            p_head.addStretch(1)
            pl.addLayout(p_head)
            lines_html = "　｜　".join(escape(str(x)) for x in (hpn.get("lines") or [])[:4]) or escape(str(hpn.get("short") or ""))
            if hpn.get("stats_lag") and hpn.get("stats_lag_reason"):
                lines_html += f"<br><span style='color:{theme.WARN}'>{escape(str(hpn['stats_lag_reason']))}</span>"
            detail_lab = QLabel(lines_html)
            detail_lab.setTextFormat(Qt.RichText)
            detail_lab.setWordWrap(True)
            pl.addWidget(detail_lab)
            self._hero_lay.addWidget(p_card)

        # ---- Row 1：左侧核心三件路线 + 右侧召唤师技能/加点/鞋/出门装 ----
        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        # 左卡：核心三件
        core_card = _frame("card")
        core_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        cl = QVBoxLayout(core_card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)
        ch = QHBoxLayout()
        ch.addWidget(QLabel("<b style='font-size:14px'>核心三件路线</b>"))
        if d.get("core_band"):
            ch.addWidget(_chip(str(d["core_band"]), "accent"))
        ch.addStretch(1)
        cl.addLayout(ch)

        cores = (d.get("builds") or {}).get("core") or []
        if cores:
            for idx, c in enumerate(cores[:3]):
                row_f = _frame("subcard")
                row_f.setMinimumHeight(48)
                rl = QHBoxLayout(row_f)
                rl.setContentsMargins(10, 7, 10, 7)
                rl.setSpacing(6)
                rl.addWidget(_chip(f"#{idx + 1}", "good" if idx == 0 else "muted"))
                sep = "→" if c.get("ordered") is True else "+"
                items = c.get("items") or []
                for j, it in enumerate(items):
                    if j > 0:
                        arr = theme.mark(QLabel(sep), muted=True)
                        rl.addWidget(arr)
                    pm = item_pixmap(self.engine.icons, it.get("id"), it.get("icon"), size=34, radius=7)
                    tip = it.get("name") or str(it.get("id") or "")
                    rl.addWidget(_icon_label(pm, 34, tip, tip))
                rl.addStretch(1)
                if show_win and c.get("win") is not None:
                    w_val = c["win"]
                    rl.addWidget(_chip(f"胜率 {_pct(w_val)}", "good" if w_val >= 0.53 else "accent"))
                cl.addWidget(row_f)
        else:
            cl.addWidget(theme.mark(QLabel("暂无核心三件统计"), muted=True))
        cl.addStretch(1)
        top_row.addWidget(core_card, 11)

        # 右卡：召唤师技能 + 加点 + 鞋子 + 出门装
        quick_card = _frame("card")
        quick_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        ql = QVBoxLayout(quick_card)
        ql.setContentsMargins(14, 12, 14, 12)
        ql.setSpacing(10)
        qtitle = QLabel("<b style='font-size:14px'>技能加点 · 召唤师技能 · 鞋与出门</b>")
        qtitle.setMinimumHeight(22)
        ql.addWidget(qtitle)

        # 技能加点徽章
        sk = d.get("skills") or []
        mx = [k for k in (sk[0].get("max") or []) if k in "QWE"] if sk else []
        if mx:
            all_keys = mx + [k for k in ("Q", "W", "E") if k not in mx]
            sk_wrap = QWidget()
            sk_wrap.setObjectName("page")
            sk_wrap.setMinimumHeight(30)
            sk_row = QHBoxLayout(sk_wrap)
            sk_row.setContentsMargins(0, 0, 0, 0)
            sk_row.setSpacing(6)
            sk_row.addWidget(theme.mark(QLabel("主副加点"), muted=True))
            for idx, k in enumerate(all_keys[:3]):
                if idx > 0:
                    sk_row.addWidget(theme.mark(QLabel(">"), muted=True))
                klab = QLabel(k)
                klab.setAlignment(Qt.AlignCenter)
                theme.mark(klab, skill="primary" if idx == 0 else "secondary" if idx == 1 else "normal")
                sk_row.addWidget(klab)
            if show_win and sk[0].get("win") is not None:
                sk_row.addWidget(_chip(f"胜率 {_pct(sk[0]['win'])}", "good"))
            sk_row.addStretch(1)
            ql.addWidget(sk_wrap)

        # 召唤师技能组合
        sums = (d.get("summoners") or [])[:2]
        if sums:
            for srow in sums:
                sr_wrap = QWidget()
                sr_wrap.setObjectName("page")
                sr_wrap.setMinimumHeight(30)
                sr = QHBoxLayout(sr_wrap)
                sr.setContentsMargins(0, 0, 0, 0)
                sr.setSpacing(6)
                for sp in srow.get("spells") or []:
                    pm = spell_pixmap(self.engine.icons, sp.get("id"), sp.get("icon"), size=26, radius=6)
                    sr.addWidget(_icon_label(pm, 26, sp.get("name", ""), sp.get("name", "")))
                stat = (f"胜率 {_pct(srow.get('win'))} · " if show_win else "") + f"出场 {_pct(srow.get('pick'))}"
                sr.addWidget(theme.mark(QLabel(stat), secondary=True))
                sr.addStretch(1)
                ql.addWidget(sr_wrap)

        # 鞋子 + 出门装
        b = d.get("builds") or {}
        bs_wrap = QWidget()
        bs_wrap.setObjectName("page")
        bs_wrap.setMinimumHeight(32)
        bs_row = QHBoxLayout(bs_wrap)
        bs_row.setContentsMargins(0, 0, 0, 0)
        bs_row.setSpacing(10)
        shoes = (b.get("shoes") or [])[:2]
        if shoes:
            sh_box = QHBoxLayout()
            sh_box.setSpacing(5)
            sh_box.addWidget(theme.mark(QLabel("鞋子"), muted=True))
            for sh in shoes:
                it = sh.get("item") or {}
                pm = item_pixmap(self.engine.icons, it.get("id"), it.get("icon"), size=28, radius=6)
                sh_box.addWidget(_icon_label(pm, 28, it.get("name", ""), it.get("name", "")))
                if show_win and sh.get("win") is not None:
                    sh_box.addWidget(theme.mark(QLabel(_pct(sh["win"])), muted=True))
            bs_row.addLayout(sh_box)
        starts = b.get("start") or []
        if starts:
            st_box = QHBoxLayout()
            st_box.setSpacing(5)
            st_box.addWidget(theme.mark(QLabel("出门"), muted=True))
            for it in (starts[0].get("items") or [])[:3]:
                pm = item_pixmap(self.engine.icons, it.get("id"), it.get("icon"), size=28, radius=6)
                st_box.addWidget(_icon_label(pm, 28, it.get("name", ""), it.get("name", "")))
            if show_win and starts[0].get("win") is not None:
                st_box.addWidget(theme.mark(QLabel(_pct(starts[0]["win"])), muted=True))
            bs_row.addLayout(st_box)
        bs_row.addStretch(1)
        ql.addWidget(bs_wrap)
        ql.addStretch(1)
        top_row.addWidget(quick_card, 10)
        self._hero_lay.addLayout(top_row)

        # ---- Row 2：商店单件推荐 & 已购进度互动卡 ----
        items_list = (rec or {}).get("items") or []
        if items_list:
            shop_card = _frame("card")
            shop_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            sl = QVBoxLayout(shop_card)
            sl.setContentsMargins(14, 12, 14, 12)
            sl.setSpacing(10)
            sh = QHBoxLayout()
            sh.setSpacing(8)
            sh.addWidget(QLabel("<b style='font-size:14px'>商店装备推荐与已购顺位</b>"))
            stage_label = (rec or {}).get("stage_label")
            if stage_label:
                sh.addWidget(_chip(stage_label, "accent"))
            next_name = next((it.get("name") for it in items_list if str(it["item_id"]) == str(next_id)), None)
            if next_name:
                sh.addWidget(_chip(f"下一件：{next_name}", "good"))
            if live_owned:
                sh.addWidget(_chip(f"局内已购 {len(live_owned)} 件", "accent"))
            else:
                sh.addWidget(theme.mark(QLabel("点击装备卡可模拟已购，局内开商店自动同步"), muted=True))
            sh.addStretch(1)
            if self._manual_owned:
                btn_rst = theme.mark(QPushButton("重置模拟已购"), ghost=True)
                btn_rst.clicked.connect(self._clear_owned)
                sh.addWidget(btn_rst)
            sl.addLayout(sh)

            next_comps = (rec or {}).get("next_components") or []
            if next_comps and next_name:
                comp_strip = _frame("subcard")
                comp_strip.setMinimumHeight(40)
                csl = QHBoxLayout(comp_strip)
                csl.setContentsMargins(10, 6, 10, 6)
                csl.setSpacing(6)
                csl.addWidget(_chip("直属合成件", "accent"))
                for ci, comp in enumerate(next_comps[:4]):
                    if ci > 0:
                        csl.addWidget(theme.mark(QLabel("+"), muted=True))
                    cid = str(comp["item_id"])
                    cname = comp.get("name") or cid
                    cprice = f" {comp['price']}g" if comp.get("price") else ""
                    pm = item_pixmap(self.engine.icons, cid, None, size=24, radius=5)
                    csl.addWidget(_icon_label(pm, 24, cname, f"{cname}{cprice}"))
                    csl.addWidget(theme.mark(QLabel(f"{cname}{cprice}"), secondary=True))
                csl.addWidget(theme.mark(QLabel(f"→ {next_name}"), muted=True))
                csl.addStretch(1)
                sl.addWidget(comp_strip)

            grid = QGridLayout()
            grid.setSpacing(8)
            for idx, it in enumerate(items_list[:8]):
                iid = str(it["item_id"])
                is_owned = iid in owned_set or bool(it.get("owned"))
                is_next = bool(next_id and iid == str(next_id) and not is_owned)
                is_rule = it.get("source") == "rule" and not is_owned
                tile = _ClickableTile(
                    "itemTile",
                    owned=is_owned,
                    next=is_next,
                    rule=is_rule,
                )
                tile.setMinimumHeight(88)
                tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
                tile.clicked.connect(lambda cid=iid: self._toggle_owned(cid))
                tl = QVBoxLayout(tile)
                tl.setContentsMargins(9, 8, 9, 8)
                tl.setSpacing(5)

                top_t = QHBoxLayout()
                top_t.setSpacing(8)
                pm = item_pixmap(self.engine.icons, iid, it.get("icon"), size=34, radius=7)
                top_t.addWidget(_icon_label(pm, 34, it.get("name", ""), it.get("name", "")))
                meta_v = QVBoxLayout()
                meta_v.setSpacing(2)
                name_lab = QLabel(f"<b>{escape(it.get('name') or iid)}</b>")
                name_lab.setTextFormat(Qt.RichText)
                meta_v.addWidget(name_lab)
                badge_txt, badge_kind = (
                    ("✓ 已购", "accent") if is_owned else
                    (f"#{it['order']} 推荐" if it.get("order") else "推荐", "good") if is_next else
                    ("规则建议", "warn") if is_rule else
                    (f"核心 #{it['order']}", "accent") if it.get("order") else
                    ("常出", "muted")
                )
                meta_v.addWidget(_chip(badge_txt, badge_kind), 0, Qt.AlignLeft)
                top_t.addLayout(meta_v, 1)
                tl.addLayout(top_t)

                pick = float(it.get("pick") or 0.0)
                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setValue(min(100, int(round(pick * 100))))
                bar.setTextVisible(False)
                theme.mark(bar, thin=True)
                tl.addWidget(bar)

                stat_str = f"选取 {_pct(pick)}" + (f" · 胜率 {_pct(it.get('win'))}" if show_win and it.get("win") is not None else "")
                tl.addWidget(theme.mark(QLabel(stat_str), muted=True))
                grid.addWidget(tile, idx // 4, idx % 4)
            sl.addLayout(grid)
            self._hero_lay.addWidget(shop_card)

        # ---- Row 3：本英雄推荐海克斯快捷预览卡（带真实图标与效果提示，一键进海克斯全榜） ----
        augs = [a for a in (d.get("augments") or []) if a.get("delta") is not None and a.get("sample") != "low"]
        augs.sort(key=lambda a: -float(a["delta"]))
        if augs:
            aug_card = _frame("card")
            aug_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            al = QVBoxLayout(aug_card)
            al.setContentsMargins(14, 12, 14, 12)
            al.setSpacing(8)
            ah = QHBoxLayout()
            ah.setSpacing(8)
            ah.addWidget(QLabel("<b style='font-size:14px'>推荐海克斯（悬停看效果说明）</b>"))
            ah.addStretch(1)
            btn_more_aug = theme.mark(QPushButton("查看完整海克斯榜 →"), pill=True)
            btn_more_aug.setCursor(Qt.PointingHandCursor)
            btn_more_aug.clicked.connect(self.open_augments.emit)
            ah.addWidget(btn_more_aug)
            al.addLayout(ah)

            agrid = QGridLayout()
            agrid.setSpacing(8)
            for idx, a in enumerate(augs[:6]):
                tile = _frame("augCard")
                tile.setMinimumHeight(52)
                tip = f"{a.get('name', '')}\n{a.get('desc', '')}".strip()
                tile.setToolTip(tip)
                tl = QHBoxLayout(tile)
                tl.setContentsMargins(9, 7, 9, 7)
                tl.setSpacing(8)
                rar = a.get("rarity") or "silver"
                pm = augment_pixmap(self.engine.icons, a.get("id"), a.get("icon"), rarity=rar, size=32, radius=7)
                tl.addWidget(_icon_label(pm, 32, a.get("name", ""), tip))
                nv = QVBoxLayout()
                nv.setSpacing(1)
                nv.addWidget(QLabel(f"<b>{escape(a.get('name') or '')}</b>"))
                sub_parts = [RARITY_CN.get(rar, "海克斯")]
                if a.get("tier"):
                    sub_parts.append(f"梯队 {a['tier']}")
                if show_win and a.get("win") is not None:
                    sub_parts.append(f"胜率 {_pct(a['win'])}")
                nv.addWidget(theme.mark(QLabel(" · ".join(sub_parts)), muted=True))
                tl.addLayout(nv, 1)
                delta = float(a["delta"])
                d_kind = "good" if delta >= 1.0 else "accent" if delta >= 0 else "bad"
                tl.addWidget(_chip(f"{delta:+.1f}%", d_kind))
                agrid.addWidget(tile, idx // 2, idx % 2)
            al.addLayout(agrid)
            self._hero_lay.addWidget(aug_card)

    def _render_enemy_card(self, enemies: dict | None, panel_data: dict | None, show_win: bool, rules_on: bool) -> None:
        _clear_layout(self._enemy_slots_lay)
        _clear_layout(self._enemy_rules_lay)
        heroes = (enemies or {}).get("heroes") or []
        for idx in range(5):
            slot = _frame("enemySlot", filled=(idx < len(heroes)))
            slot.setFixedSize(48, 48)
            sl = QVBoxLayout(slot)
            sl.setContentsMargins(3, 3, 3, 3)
            if idx < len(heroes):
                eh = heroes[idx]
                ehid = str(eh["hero_id"])
                ename = eh.get("name") or ehid
                pm = hero_pixmap(self.engine.store, self.engine.icons, ehid, size=40, radius=7)
                btn = QPushButton()
                btn.setFlat(True)
                btn.setFixedSize(42, 42)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip(f"{ename}（点击移除）")
                if not pm.isNull():
                    btn.setIcon(QIcon(pm))
                    btn.setIconSize(pm.size())
                else:
                    btn.setText(ename[:2])
                btn.clicked.connect(lambda _=False, cid=ehid: self._remove_enemy(cid))
                sl.addWidget(btn)
            else:
                plus = theme.mark(QLabel("+"), muted=True)
                plus.setAlignment(Qt.AlignCenter)
                sl.addWidget(plus)
            self._enemy_slots_lay.addWidget(slot)

        self.btn_clear_enemies.setVisible(bool(heroes))
        if not heroes:
            self._enemy_summary.setText(
                f"<span style='color:{theme.MUTED}'>进对局读条时自动识别敌方 5 人；"
                f"现在也可以点右上角 <b>多法伤 / 多物理 / 多坦克 / 多回血</b> 预设或在右侧添加敌方英雄立刻体验规则推荐。</span>"
            )
            self._enemy_rules_box.hide()
            return

        prof = (enemies or {}).get("profile") or {}
        tags = prof.get("tags") or []
        names = "、".join(escape(h.get("name") or h["hero_id"]) for h in heroes)
        counts = (
            f"法伤 {prof.get('ap_count', 0)} · 物理 {prof.get('ad_count', 0)}"
            f" · 坦克 {prof.get('tank_count', 0)} · 回复 {prof.get('heal_count', 0)}"
            f" · 护盾 {prof.get('shield_count', 0)}"
        )
        tag_html = " ".join(f"<b style='color:{theme.WARN}'>[{escape(t)}]</b>" for t in tags[:4])
        opening = (enemies or {}).get("opening_analysis") or (panel_data or {}).get("opening_analysis") or {}
        open_line = opening.get("summary_line") or ""
        open_html = (
            f"<br><span style='color:{theme.TEXT_2}'><b>阵容对位分析</b>（规则推荐 · 非统计结论）：{escape(open_line)}</span>"
            if open_line and rules_on
            else ""
        )
        self._enemy_summary.setText(
            f"<b>敌方阵容：</b>{names}　<span style='color:{theme.MUTED}'>{counts}</span> {tag_html}{open_html}"
        )

        rules = (panel_data or {}).get("rule_adjustments") or []
        tips = (panel_data or {}).get("counter_tips") or []
        if not rules_on:
            self._enemy_rules_box.show()
            self._enemy_rules_lay.addWidget(theme.mark(QLabel("已在设置中关闭「按敌方阵容规则提示抗性装备」"), muted=True))
            return
        if not panel_data:
            self._enemy_rules_box.show()
            self._enemy_rules_lay.addWidget(theme.mark(QLabel("选择我方英雄后，这里会结合该英雄常出装给出针对性抗性建议"), muted=True))
            return
        if not rules and not tips:
            self._enemy_rules_box.show()
            self._enemy_rules_lay.addWidget(theme.mark(QLabel("当前敌方伤害构成较均衡，按上方常规核心出装即可"), muted=True))
            return

        self._enemy_rules_box.show()
        for r in rules[:3]:
            rc = _frame("ruleCard")
            rl = QHBoxLayout(rc)
            rl.setContentsMargins(10, 8, 10, 8)
            rl.setSpacing(8)
            iid = str(r.get("item_id") or "")
            pm = item_pixmap(self.engine.icons, iid, r.get("icon"), size=34, radius=7)
            rl.addWidget(_icon_label(pm, 34, r.get("name", ""), r.get("name", "")))
            tv = QVBoxLayout()
            tv.setSpacing(2)
            tv.addWidget(QLabel(f"<b style='color:{theme.WARN}'>{escape(r.get('name') or iid)}</b>"))
            extra = f" · 胜率 {_pct(r.get('base_win'))}" if show_win and r.get("base_win") is not None else ""
            tv.addWidget(theme.mark(QLabel(f"持有 {_pct(r.get('base_pick'))}{extra}"), muted=True))
            reason = r.get("component_tip") or r.get("rule_reason") or ""
            if reason:
                rlab = theme.mark(QLabel(reason), secondary=True)
                rlab.setWordWrap(True)
                tv.addWidget(rlab)
            rl.addLayout(tv, 1)
            self._enemy_rules_lay.addWidget(rc, 1)
        if not rules and tips:
            tip_box = _frame("ruleCard")
            tl = QVBoxLayout(tip_box)
            tl.setContentsMargins(10, 8, 10, 8)
            tl.setSpacing(3)
            for t in tips[:2]:
                tlab = theme.mark(QLabel(f"· {t.get('text') or ''}（规则推荐 · 非统计结论）"), secondary=True)
                tlab.setWordWrap(True)
                tl.addWidget(tlab)
            self._enemy_rules_lay.addWidget(tip_box, 1)


class AugmentsBoard(QWidget):
    """「海克斯选择」页下半部分：当前英雄按棱彩 / 黄金 / 白银筛选的推荐海克斯卡片榜。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rarity = "all"
        self._augments: list[dict] = []
        self._hero_name = ""
        self._show_win = True
        self._icons = None
        self._patch_meta: dict = {}
        self._last_sig = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        self._title = QLabel("<b style='font-size:14px'>当前英雄推荐海克斯榜单</b>")
        self._title.setTextFormat(Qt.RichText)
        head.addWidget(self._title)
        head.addStretch(1)
        self._filter_btns: dict[str, QPushButton] = {}
        for code, text in (("all", "全部"), ("prismatic", "棱彩"), ("gold", "黄金"), ("silver", "白银")):
            btn = theme.mark(QPushButton(text), filter=True, active=(code == "all"))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=code: self._set_rarity(c))
            head.addWidget(btn)
            self._filter_btns[code] = btn
        lay.addLayout(head)

        self._patch_banner = QLabel()
        self._patch_banner.setTextFormat(Qt.RichText)
        self._patch_banner.setWordWrap(True)
        self._patch_banner.hide()
        lay.addWidget(self._patch_banner)

        self._grid_wrap = QWidget()
        self._grid_wrap.setObjectName("page")
        self._grid = QGridLayout(self._grid_wrap)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(8)
        lay.addWidget(self._grid_wrap)

    def _set_rarity(self, code: str) -> None:
        self._rarity = code
        for c, btn in self._filter_btns.items():
            btn.setProperty("active", c == code)
            if btn.style():
                btn.style().unpolish(btn)
                btn.style().polish(btn)
        self._last_sig = None
        self._rebuild()

    def set_data(self, hero_name: str, augments: list[dict], show_win: bool, icons=None, patch_meta: dict | None = None) -> None:
        iv = getattr(icons, "version", 0) if icons is not None else 0
        pm = patch_meta if isinstance(patch_meta, dict) else {}
        sig = (
            hero_name,
            len(augments),
            self._rarity,
            show_win,
            theme.current_mode(),
            iv,
            pm.get("patch"),
            pm.get("stats_lag"),
            tuple((a.get("id"), a.get("name"), a.get("delta"), (a.get("patch_change") or {}).get("badge")) for a in augments[:12]),
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig
        self._hero_name = hero_name
        self._augments = list(augments)
        self._show_win = show_win
        self._icons = icons
        self._patch_meta = pm
        self._rebuild()

    def _rebuild(self) -> None:
        _clear_layout(self._grid)
        pm_meta = self._patch_meta or {}
        if pm_meta.get("patch") and (pm_meta.get("stats_lag") or pm_meta.get("augment_count")):
            if pm_meta.get("stats_lag"):
                msg = escape(str(pm_meta.get("stats_lag_reason") or f"{pm_meta['patch']} 强化符文已有版本改动，统计胜率同步存在延迟"))
                self._patch_banner.setText(
                    f"<span style='color:{theme.WARN}'><b>⚠ 版本改动提醒：</b>{msg}（以下带角标的符文已受本版本调整）</span>"
                )
            else:
                self._patch_banner.setText(
                    f"<span style='color:{theme.MUTED}'>已同步 {escape(str(pm_meta['patch']))} 海克斯大乱斗公告："
                    f"受版本增强/削弱/新增影响的强化符文已标注角标，悬停可查看完整改动。</span>"
                )
            self._patch_banner.show()
        else:
            self._patch_banner.hide()

        if not self._augments:
            self._title.setText("<b style='font-size:14px'>英雄推荐海克斯榜单</b>")
            self._grid.addWidget(theme.mark(QLabel("选择英雄后，这里会展示该英雄各阶梯（棱彩 / 黄金 / 白银）高胜率增幅海克斯"), muted=True), 0, 0)
            return
        self._title.setText(f"<b style='font-size:14px'>{escape(self._hero_name)} · 推荐海克斯榜单</b>")
        rows = [
            a for a in self._augments
            if (a.get("delta") is not None and a.get("sample") != "low" or isinstance(a.get("patch_change"), dict))
            and (self._rarity == "all" or a.get("rarity") == self._rarity)
        ]
        # 高胜率增幅排前；有版本改动的新海克斯（尚无胜率样本）排在其后仍可见
        rows.sort(key=lambda a: (0 if a.get("delta") is not None and a.get("sample") != "low" else 1, -float(a["delta"]) if a.get("delta") is not None else 0.0))
        if not rows:
            self._grid.addWidget(theme.mark(QLabel("该稀有度暂无足够样本的推荐海克斯"), muted=True), 0, 0)
            return
        for idx, a in enumerate(rows[:12]):
            card = _frame("augCard")
            card.setMinimumHeight(54)
            pc = a.get("patch_change") if isinstance(a.get("patch_change"), dict) else None
            tip_parts = [str(a.get("name") or ""), str(a.get("desc") or "")]
            if pc:
                tip_parts.append(f"\n【{pc.get('badge', '版本改动')}】")
                tip_parts.extend(str(ln) for ln in (pc.get("lines") or ()))
                if pc.get("stats_lag") and pc.get("stats_lag_reason"):
                    tip_parts.append(f"提示：{pc['stats_lag_reason']}")
            tip = "\n".join(x for x in tip_parts if x).strip()
            card.setToolTip(tip)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(8)
            rar = a.get("rarity") or "silver"
            pm = augment_pixmap(self._icons, a.get("id"), a.get("icon"), rarity=rar, size=34, radius=7)
            cl.addWidget(_icon_label(pm, 34, a.get("name", ""), tip))
            r_kind = "prism" if rar == "prismatic" else "warn" if rar == "gold" else "muted"
            nv = QVBoxLayout()
            nv.setSpacing(1)
            nv.addWidget(QLabel(f"<b>{escape(a.get('name') or '')}</b>"))
            sub_parts = [RARITY_CN.get(rar, "海克斯")]
            if a.get("tier"):
                sub_parts.append(f"梯队 {a['tier']}")
            if self._show_win and a.get("win") is not None:
                sub_parts.append(f"胜率 {_pct(a['win'])}")
            nv.addWidget(theme.mark(QLabel(" · ".join(sub_parts)), muted=True))
            if pc:
                p_dir = str(pc.get("direction") or "adjust")
                p_col = {"nerf": theme.BAD, "buff": theme.GOOD, "new": theme.PRISM}.get(p_dir, theme.WARN)
                p_ico = {"nerf": "⚠", "buff": "▲", "new": "✦"}.get(p_dir, "◆")
                p_short = escape(str(pc.get("short") or "版本平衡调整"))
                p_lag = "（数据延迟）" if pc.get("stats_lag") else ""
                plab = QLabel(f"<span style='color:{p_col};font-size:11px'>{p_ico} {p_short}{p_lag}</span>")
                plab.setTextFormat(Qt.RichText)
                plab.setWordWrap(True)
                nv.addWidget(plab)
            cl.addLayout(nv, 1)
            if pc and pc.get("badge"):
                p_kind = {"nerf": "bad", "buff": "good", "new": "prism"}.get(str(pc.get("direction") or ""), "warn")
                cl.addWidget(_chip(str(pc["badge"]), p_kind))
            cl.addWidget(_chip(RARITY_CN.get(rar, "海克斯"), r_kind))
            if a.get("delta") is not None:
                delta = float(a["delta"])
                d_kind = "good" if delta >= 1.0 else "accent" if delta >= 0 else "bad"
                cl.addWidget(_chip(f"{delta:+.1f}%", d_kind))
            self._grid.addWidget(card, idx // 2, idx % 2)


class HeroRankingBoard(QWidget):
    """「英雄排行」页：离线全英雄胜率梯度榜（参考 resg.top，支持定位/梯队筛选、排序与点击进详情）。"""

    hero_picked = Signal(str)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._role = "all"
        self._grade = "all"
        self._sort_by = "win"
        self._all_rows: list[dict] = []
        self._last_sig = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 4)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(QLabel("<b style='font-size:15px'>全英雄胜率排行</b>"))
        self._meta_chip = _chip("173 位英雄", "accent")
        head.addWidget(self._meta_chip)
        head.addStretch(1)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("筛选英雄（中文 / 拼音 / 别名）")
        self.filter_edit.setFixedWidth(220)
        self.filter_edit.textChanged.connect(self._render_rows)
        head.addWidget(self.filter_edit)
        lay.addLayout(head)

        # 定位筛选行
        role_row = QHBoxLayout()
        role_row.setSpacing(6)
        self._role_btns: dict[str, QPushButton] = {}
        for code, text in ROLE_FILTERS:
            btn = theme.mark(QPushButton(text), filter=True, active=(code == "all"))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=code: self._set_role(c))
            role_row.addWidget(btn)
            self._role_btns[code] = btn
        role_row.addStretch(1)
        lay.addLayout(role_row)

        # 梯队 + 排序行
        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        sub_row.addWidget(theme.mark(QLabel("梯队"), muted=True))
        self._grade_btns: dict[str, QPushButton] = {}
        for code, text in (("all", "全部"), ("S", "S"), ("A", "A"), ("B", "B"), ("C", "C"), ("D", "D")):
            btn = theme.mark(QPushButton(text), filter=True, active=(code == "all"))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=code: self._set_grade(c))
            sub_row.addWidget(btn)
            self._grade_btns[code] = btn
        sub_row.addStretch(1)
        sub_row.addWidget(theme.mark(QLabel("排序"), muted=True))
        self._sort_btns: dict[str, QPushButton] = {}
        for code, text in (("win", "胜率"), ("pick", "出场率"), ("games", "对局数")):
            btn = theme.mark(QPushButton(text), filter=True, active=(code == "win"))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=code: self._set_sort(c))
            sub_row.addWidget(btn)
            self._sort_btns[code] = btn
        lay.addLayout(sub_row)

        # 排行表格
        self.table = QTableWidget(0, 6)
        self.table.setObjectName("tierTable")
        self.table.setHorizontalHeaderLabels(["排名", "英雄", "梯队", "胜率", "出场率", "对局数"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setCursor(Qt.PointingHandCursor)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.cellClicked.connect(self._on_row_clicked)
        lay.addWidget(self.table, 1)

    def _polish_group(self, btns: dict[str, QPushButton], active_code: str) -> None:
        for c, b in btns.items():
            b.setProperty("active", c == active_code)
            if b.style():
                b.style().unpolish(b)
                b.style().polish(b)

    def _set_role(self, code: str) -> None:
        self._role = code
        self._polish_group(self._role_btns, code)
        self._render_rows()

    def _set_grade(self, code: str) -> None:
        self._grade = code
        self._polish_group(self._grade_btns, code)
        self._render_rows()

    def _set_sort(self, code: str) -> None:
        self._sort_by = code
        self._polish_group(self._sort_btns, code)
        self._render_rows()

    def _on_row_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 1)
        if item is not None:
            hid = item.data(Qt.UserRole)
            if hid:
                self.hero_picked.emit(str(hid))

    def refresh_from(self, snap: dict) -> None:
        dd = snap.get("data") or {}
        show_win = snap.get("settings", {}).get("show_winrate", True)
        sig = (dd.get("band_effective"), dd.get("patch"), dd.get("date"), show_win, theme.current_mode())
        if sig == self._last_sig and self._all_rows:
            return
        self._last_sig = sig
        self._show_win = show_win
        self._all_rows = self.engine.hero_tier_list() if hasattr(self.engine, "hero_tier_list") else []
        patch = dd.get("patch") or ""
        band = dd.get("band_effective") or "全体"
        self._meta_chip.setText(f"{len(self._all_rows)} 位英雄" + (f" · {patch}" if patch else ""))
        self._render_rows()

    def _render_rows(self) -> None:
        q = self.filter_edit.text().strip().lower()
        rows = []
        for r in self._all_rows:
            if self._role != "all" and self._role not in r.get("roles", ()):
                continue
            if self._grade != "all" and r.get("grade") != self._grade:
                continue
            if q and q not in r["name"].lower() and q not in r["nick"].lower() and q not in r.get("keywords", ""):
                continue
            rows.append(r)

        if self._sort_by == "pick":
            rows.sort(key=lambda x: -(x.get("pick") or 0.0))
        elif self._sort_by == "games":
            rows.sort(key=lambda x: -(x.get("games") or 0))
        else:
            rows.sort(key=lambda x: (x["rank"] if x["rank"] is not None else 9999, -(x.get("win") or 0.0)))

        self.table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            self.table.setRowHeight(idx, 42)
            rk_item = QTableWidgetItem(f"#{r['rank']}" if r.get("rank") else "—")
            rk_item.setTextAlignment(Qt.AlignCenter)
            rk_item.setForeground(QColor(theme.MUTED))
            self.table.setItem(idx, 0, rk_item)

            hero_item = QTableWidgetItem(f" {r['name']}  {r['nick']}".rstrip())
            hero_item.setData(Qt.UserRole, r["id"])
            pm = hero_pixmap(self.engine.store, self.engine.icons, r["id"], size=30, radius=7)
            if not pm.isNull():
                hero_item.setIcon(QIcon(pm))
            self.table.setItem(idx, 1, hero_item)

            grade = r.get("grade") or "—"
            g_item = QTableWidgetItem(grade)
            g_item.setTextAlignment(Qt.AlignCenter)
            g_col = GRADE_COLORS.get(grade, theme.MUTED)
            g_item.setForeground(QColor(g_col))
            f = g_item.font()
            f.setBold(True)
            g_item.setFont(f)
            self.table.setItem(idx, 2, g_item)

            win_val = r.get("win")
            w_txt = _pct(win_val) if getattr(self, "_show_win", True) else "—"
            w_item = QTableWidgetItem(w_txt)
            w_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if win_val is not None:
                w_item.setForeground(QColor(theme.GOOD if win_val >= 0.52 else theme.ACCENT if win_val >= 0.495 else theme.BAD))
                wf = w_item.font()
                wf.setBold(True)
                w_item.setFont(wf)
            self.table.setItem(idx, 3, w_item)

            p_item = QTableWidgetItem(_pct(r.get("pick")))
            p_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            p_item.setForeground(QColor(theme.TEXT_2))
            self.table.setItem(idx, 4, p_item)

            games = r.get("games")
            g_txt = f"{games/10000:.1f}万" if isinstance(games, (int, float)) and games >= 10000 else (str(games) if games else "—")
            gm_item = QTableWidgetItem(g_txt)
            gm_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            gm_item.setForeground(QColor(theme.MUTED))
            self.table.setItem(idx, 5, gm_item)
