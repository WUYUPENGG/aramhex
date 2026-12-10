"""游戏内悬浮层（PySide6）。

- 小按钮：常驻游戏窗口右上角，点一下展开/收起详情（英雄、推荐出装、加点、识别状态）。
  点完按钮、候选或链接后把焦点还给游戏，免得空格等按键落在浮窗上；展开后鼠标离开
  AUTO_HIDE_SECONDS 秒自动收起（正在搜索框里打字时不收；进游戏没认出英雄自动展开的，选好英雄前不收）。
- 卡片标签：识别到三选一时，在每张卡的标题下方显示「首选 / 可选 / 可考虑刷新」与依据。
  标签层对鼠标完全透明，不挡游戏点击；浮窗可以正常截图和录屏。
  只在用于识别的截图里涂掉助手绘制的区域，避免识别到自己的文字。
只有无边框/窗口化模式下悬浮层才能盖在游戏上面。
"""

from __future__ import annotations

import copy
import logging
import time
from html import escape

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

from .. import cloud, crashlog, recommend
from ..config import OVERLAY_BGS
from ..recommend import NODATA_NOTE
from ..vision import window as win
from .. import patch
from . import buildview, frame_styles, single_instance
from .autoshot import AutoShot

from .data_status import data_status_html
from .herosearch import hero_completer
from .hotkey import GameHotkey

log = logging.getLogger(__name__)

RARITY_CN = {"silver": "白银", "gold": "黄金", "prismatic": "棱彩"}
VERDICT = {"best": ("首选", QColor(95, 211, 141)), "ok": ("可选", QColor(98, 168, 255)),
           "reroll": ("可考虑刷新", QColor(255, 122, 107)),
           "rerolled_low": ("偏弱 · 已重随", QColor(239, 138, 98)),
           "unknown": ("未知", QColor(150, 150, 150)),
           "nodata": ("无数据", QColor(150, 150, 150))}
# 某张卡没认出的前几秒写「识别中」：多是三选一刚弹出、卡还在翻，字没读全，1–2 秒内就能认出（1.1.4）。
# 过了这个时间还认不出（新卡、被挡住）才写「未知」
READING_S = 2.0


AUTO_HIDE_SECONDS = 5
BUTTON_REVEAL_SECONDS = 1.5
# 1.1.7：游戏内按钮由 40 放大到 48（逻辑像素）；按需模式的感应范围在按钮外再留 24（原 8），更容易找到
GAME_BUTTON = 48
REVEAL_PAD = 24
# 1.1.7：对局里第一次海克斯选择结束之前，按钮一直显示，让玩家知道它在哪；选完 FIRST_OFFER_HIDE_SECONDS 秒后
# 按钮连同详情直接隐藏，之后鼠标移到原位置附近再出现。没认出英雄时详情一直开着提示手动选，不受这条影响。
# 中途才打开助手、等不到第一次选择时，进对局 PIN_MAX_SECONDS 秒后也不再固定显示（读条也算在对局里）。
FIRST_OFFER_HIDE_SECONDS = 0.5
PIN_MAX_SECONDS = 300


def _dpr() -> float:
    s = QGuiApplication.primaryScreen()
    return s.devicePixelRatio() if s else 1.0


def _logical(x: float) -> int:
    return int(round(x / _dpr()))


def _overflow(actual, rect) -> bool:
    """实际窗口超出要盖住的范围（哪怕 1 像素，可能已经伸到相邻显示器上）。"""
    return (actual.left < rect.left or actual.top < rect.top
            or actual.right > rect.right or actual.bottom > rect.bottom)


def _gap(actual, rect) -> int:
    """实际窗口比要盖住的范围小了多少像素（取各边最大）。"""
    return max(actual.left - rect.left, actual.top - rect.top,
               rect.right - actual.right, rect.bottom - actual.bottom, 0)


def _flags(widget: QWidget, click_through: bool) -> None:
    f = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
    if click_through:
        f |= Qt.WindowTransparentForInput
    widget.setWindowFlags(f)
    widget.setAttribute(Qt.WA_TranslucentBackground)
    widget.setAttribute(Qt.WA_ShowWithoutActivating)


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _unit(height: int) -> float:
    """游戏画面里 1 个「1080P 像素」等于几个屏幕物理像素：标签按这个缩放，跟卡片一样大小，
    不管游戏分辨率、Windows 缩放是多少。"""
    return min(3.0, max(0.6, height / 1080))


def _rect_text(r) -> str:
    return f"{r.left},{r.top} {r.width}x{r.height}" if r else "无"


# 标签放在卡片下方时，标签底边在标题中心往下多少（1080P 像素）：卡片内框底边约在 248
BOTTOM_EDGE = 236
HINT_HEAD_H, HINT_ROW_H, HINT_NOTE_H = 24, 30, 28  # 命运之武器装备提示：标题行、每件装备、没有够格装备时那一行
HINT_ICON, HINT_PAD = 22, 8
HINT_TITLE = "首件传说装备"


def hint_title(hint) -> str:
    """命运之武器提示的标题；选了分段时带上用的是哪档（「前 5%」或「全体」）。"""
    band = hint.get("band_label")
    return f"{HINT_TITLE} · {band}" if band else HINT_TITLE


HINT_BG = QColor(16, 20, 28, 170)  # 半透明：只是浮在卡片空白处，不当遮罩用


def _paint_glass_card(
    p: QPainter,
    rect: QRect,
    *,
    radius: int = 8,
    border_color: QColor | None = None,
    border_width: float = 1.0,
    alpha: int = 228,
    glow: bool = False,
) -> None:
    """绘制高质感深海磨砂玻璃卡片（垂直微渐变 + 顶部 1px 镜面高光线 + 可选外微光）。"""
    if glow and border_color is not None:
        glow_col = QColor(border_color.red(), border_color.green(), border_color.blue(), 58)
        p.setPen(QPen(glow_col, 4))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)

    grad = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
    grad.setColorAt(0.0, QColor(22, 29, 44, min(250, alpha)))
    grad.setColorAt(1.0, QColor(10, 14, 22, min(255, alpha + 16)))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(rect, radius, radius)

    # 顶部 1px 镜面高光线，提升玻璃立体层次感
    if rect.width() > 24 and rect.height() > 16:
        p.setPen(QPen(QColor(255, 255, 255, 42), 1))
        p.drawLine(rect.left() + radius, rect.top() + 1, rect.right() - radius, rect.top() + 1)

    if border_color is not None and border_width > 0:
        p.setPen(QPen(border_color, border_width))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)


class _Layer(QWidget):
    """盖在游戏或客户端上的透明层，对鼠标完全透明。

    按物理像素摆放（和截图同一套坐标），每次都读回窗口实际位置再画：以前按主显示器的缩放比例
    换算成 Qt 坐标再摆、从不核对，Windows 缩放不是 100%（例如 2K 屏 125%、游戏开 1080P 窗口）时
    有玩家看到标签放大、偏到卡片外面。位置或缩放有变化时记一行日志，方便查问题。"""

    name = "标注层"

    def __init__(self):
        super().__init__()
        _flags(self, click_through=True)
        self.origin = QPoint(0, 0)
        self.target_h = 1080
        self._diag = None
        self._fit: tuple | None = None  # (要盖住的, 摆完的实际位置)：分数缩放下摆不准时记住，不再反复重摆

    def hideEvent(self, e):
        win.set_drawn(type(self).__name__, [])
        super().hideEvent(e)

    def _publish(self, rects, k: float) -> None:
        """登记这次画在哪：rects 是画布坐标（QRect），乘 k 再加窗口左上角就是屏幕物理像素。
        识别截图会把这些地方涂掉（浮窗不再对截图隐身）。"""
        ox, oy, pad = self.origin.x(), self.origin.y(), 2
        win.set_drawn(type(self).__name__, [
            win.Rect(int(ox + r.x() * k) - pad, int(oy + r.y() * k) - pad,
                     int(r.width() * k) + 2 * pad, int(r.height() * k) + 2 * pad) for r in rects])

    def _scale(self) -> float:
        return self.devicePixelRatioF() if win.IS_WINDOWS else _dpr()

    def _place_qt(self, rect) -> None:
        geo = QRect(_logical(rect.left), _logical(rect.top), _logical(rect.width), _logical(rect.height))
        if self.geometry() != geo:
            self.setGeometry(geo)
        self.origin = QPoint(rect.left, rect.top)
        if not self.isVisible():
            self.show()

    def _place(self, rect, target_hwnd: int = 0, target_h: int | None = None) -> None:
        self.target_h = target_h or rect.height
        if not win.IS_WINDOWS:
            return self._place_qt(rect)
        if not self.isVisible():
            self.show()
        hwnd = int(self.winId())
        actual = win.window_rect(hwnd)
        if actual is None:  # 读不到窗口位置（没有真窗口的无界面测试等）：按 Qt 坐标摆
            return self._place_qt(rect)
        fit = self._fit if self._fit and self._fit[0] == rect else None
        if not cloud.feature("overlay_fit"):  # 云控关掉：按 1.1.1 每次对不上就重摆
            if actual != rect:
                win.set_window_rect(hwnd, rect)
                actual = win.window_rect(hwnd) or rect
        elif actual != rect and (fit is None or actual != fit[1]):
            # 缩放 1.25/1.5 时 Qt 按逻辑像素取整，窗口会比要求多出 1 像素（双屏时伸到另一块屏上），
            # 原来每次刷新都再 SetWindowPos 一次。往里收掉多出的部分再摆一次；同一个目标只调一轮，
            # 之后窗口还在这一轮摆出的位置就不再动
            win.set_window_rect(hwnd, rect)
            actual = win.window_rect(hwnd) or rect
            if _overflow(actual, rect):
                inner = win.Rect(rect.left, rect.top, rect.width - max(0, actual.right - rect.right),
                                 rect.height - max(0, actual.bottom - rect.bottom))
                win.set_window_rect(hwnd, inner)
                actual = win.window_rect(hwnd) or inner
            self._fit = (rect, actual)
        self.origin = QPoint(actual.left, actual.top)
        key = (rect, actual, round(self._scale(), 3))
        if key != self._diag:
            self._diag = key
            screens = "；".join(
                f"{sc.name()} {sc.geometry().x()},{sc.geometry().y()} {sc.geometry().width()}x{sc.geometry().height()}"
                f" 缩放{sc.devicePixelRatio():g}" for sc in QGuiApplication.screens())
            (log.warning if _overflow(actual, rect) or _gap(actual, rect) > 2 else log.info)(
                "%s：要盖住 %s，实际 %s，浮层缩放 %g；目标窗口 %s；本程序 %s；屏幕 %s", self.name,
                _rect_text(rect), _rect_text(actual), self._scale(), win.dpi_info(target_hwnd) or "?",
                win.dpi_info() or "?", screens)


class BadgeLayer(_Layer):
    """盖在三张卡标签那一块的透明层（不铺满游戏画面），只画三张卡的标签。"""

    name = "三选一标签"
    # 标签和装备提示最远画到标题框外多少（1080P 像素）：左右按最宽的装备提示 340 的一半再留余量，
    # 上方留够标签（可能两行），下方到卡片底边 BOTTOM_EDGE；装备提示都在卡片说明那块
    BAND_SIDE, BAND_ABOVE, BAND_BELOW = 200, 300, BOTTOM_EDGE + 40
    EDGE = 4  # 离游戏画面边缘至少留几个物理像素

    def __init__(self):
        super().__init__()
        self.snapshot: dict = {}
        self.icons = None
        self._painted = None
        self.frame_style: str = frame_styles.DEFAULT_FRAME_STYLE
        self.low_power_mode: bool = False
        self._anim_phase: float = 0.0
        self._anim_t0: float = time.monotonic()
        self._best_regions: list[QRegion] = []
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._on_anim_tick)

    def hideEvent(self, e):
        self._anim_timer.stop()
        self._best_regions = []
        self._painted = None
        super().hideEvent(e)

    def _sync_anim_timer(self) -> None:
        want = (
            self.isVisible()
            and not self.low_power_mode
            and self.frame_style != "classic"
            and bool(self._best_regions)
        )
        if want:
            if not self._anim_timer.isActive():
                self._anim_t0 = time.monotonic()
                self._anim_timer.start()
        elif self._anim_timer.isActive():
            self._anim_timer.stop()

    def _on_anim_tick(self) -> None:
        if (
            not self.isVisible()
            or self.low_power_mode
            or self.frame_style == "classic"
            or not self._best_regions
        ):
            self._anim_timer.stop()
            return
        self._anim_phase = ((time.monotonic() - self._anim_t0) * 0.45) % 1.0
        dirty = QRegion()
        for reg in self._best_regions:
            dirty |= reg
        if not dirty.isEmpty():
            self.update(dirty)

    def band(self, rect, boxes) -> "win.Rect":
        """标签层的位置：三张卡标题框往外扩一圈，限制在游戏画面里、离边缘 EDGE 像素。

        以前铺满整个游戏画面，Windows 缩放 150% 时 2560 宽的层被 Qt 取整成 2561，多出的 1 像素
        压到右边的副屏上；置顶的透明窗口横跨两块屏，游戏选海克斯时明显掉帧，有时切出去再切回来才恢复
        （10-24 多个双屏玩家反馈，日志里「要盖住 0,0 2560x1440，实际 0,0 2561x1440」）。
        只盖中间这一块，取整多一两个像素也碰不到屏幕边缘，盖住的面积也小得多。"""
        unit = _unit(rect.height)
        known = [b for b in boxes or [] if b]
        x0, y0 = rect.left + self.EDGE, rect.top + self.EDGE
        x1, y1 = rect.right - self.EDGE, rect.bottom - self.EDGE
        if known:
            x0 = max(x0, int(min(b[0] for b in known) - self.BAND_SIDE * unit))
            x1 = min(x1, int(max(b[2] for b in known) + self.BAND_SIDE * unit))
            y0 = max(y0, int(min(b[1] for b in known) - self.BAND_ABOVE * unit))
            y1 = min(y1, int(max(b[3] for b in known) + self.BAND_BELOW * unit))
        if x1 - x0 < 50 or y1 - y0 < 50:  # 框不在画面里（异常）：退回整个画面（仍离边缘 EDGE）
            x0, y0 = rect.left + self.EDGE, rect.top + self.EDGE
            x1, y1 = rect.right - self.EDGE, rect.bottom - self.EDGE
        return win.Rect(x0, y0, x1 - x0, y1 - y0)

    def update_from(self, snap: dict, rect, hwnd: int = 0) -> None:
        self.snapshot = snap
        ev, offer = snap.get("evaluation"), snap.get("offer")
        if not ev or not offer or rect is None:
            self._anim_timer.stop()
            self._best_regions = []
            self.hide()
            return
        settings = snap.get("settings") or {}
        self.frame_style = frame_styles.normalize_frame_style(settings.get("frame_style"))
        self.low_power_mode = bool(settings.get("low_power_mode", False))
        self._place(self.band(rect, offer.get("boxes")), hwnd, target_h=rect.height)
        # 内容不变时不重画；单列刷新只更新显示变化的标签，避免另外两张一起闪。
        geometry = (offer.get("boxes"), offer.get("padded"), self.origin.x(), self.origin.y(),
                    self.target_h, round(self._scale(), 3), self.size())
        cards = {}
        best_regions: list[QRegion] = []
        factor = _unit(self.target_h) / self._scale()
        for r, label, color, lines, badge, hint_rect, *_ in self._badge_layout(snap):
            region = QRegion()
            badge_region = QRegion()
            for bounds in (badge, hint_rect):
                if bounds is not None:
                    logical = QRectF(bounds.x()*factor, bounds.y()*factor,
                                     bounds.width()*factor, bounds.height()*factor)
                    padded = logical.toAlignedRect().adjusted(-10, -10, 10, 10)
                    region |= padded
                    if bounds is badge:
                        badge_region |= padded
            if r.get("verdict") == "best" and not badge_region.isEmpty():
                best_regions.append(badge_region)
            hint = r.get("item_hint")
            hint_win = settings.get("show_winrate", True) if hint else None
            visual = (label, color.rgba(), lines, hint, hint_win, badge, hint_rect, self.frame_style)
            cards[r["index"]] = (copy.deepcopy(visual), region)
        self._best_regions = best_regions
        previous = self._painted
        self._painted = (copy.deepcopy(geometry), cards)
        if previous is None or previous[0] != geometry:
            self.update()
        else:
            dirty = QRegion()
            for index in previous[1].keys() | cards.keys():
                before, after = previous[1].get(index), cards.get(index)
                if before is None or after is None or before[0] != after[0]:
                    if before is not None:
                        dirty |= before[1]
                    if after is not None:
                        dirty |= after[1]
            if not dirty.isEmpty():
                self.update(dirty)
        self._sync_anim_timer()

    def _badge_layout(self, snap):
        ev, offer = snap["evaluation"], snap["offer"]
        show_win = snap.get("settings", {}).get("show_winrate", True)
        # 选了放下方就一直放下方：以前先截图量描述写到哪、放不下整组回标题上方，卡片淡入时半透明，
        # 后面的血条和名字透出来被当成描述，刷新后常误判跳回上方，玩家以为设置没生效
        below = snap.get("settings", {}).get("badge_position") == "bottom"
        # 下面都按「1080P 像素」算：标签大小跟着卡片走
        unit = _unit(self.target_h)
        ox, oy = self.origin.x(), self.origin.y()
        f_big = QFont("Microsoft YaHei UI", 12, QFont.Bold)
        f_small = QFont("Microsoft YaHei UI", 9)
        fm_big, fm_small = QFontMetrics(f_big, self), QFontMetrics(f_small, self)
        boxes = offer.get("boxes") or []
        known = [b for b in boxes if b]
        items = []
        for r in ev["slots"]:
            i = r["index"]
            pending = offer.get("pending_columns") or ()
            if i < len(pending) and pending[i]:
                continue  # 不画待确认列的旧分数、评级及装备提示；另外两列保持可见。
            box = boxes[i] if i < len(boxes) else None
            if box is None and len(known) >= 2:
                continue
            if box is None:
                continue
            x0 = (box[0] - ox) / unit
            x1 = (box[2] - ox) / unit
            y0 = (box[1] - oy) / unit
            cx = (x0 + x1) / 2
            label, color = VERDICT.get(r["verdict"], VERDICT["unknown"])
            unread = offer.get("unread_since") or ()
            since = unread[i] if i < len(unread) and not r.get("augment_id") else None
            if since is not None and time.monotonic() - since < READING_S:
                label = "识别中…"
            if r["verdict"] == "best" and r.get("sample_warning"):
                label = "相对较好 · 仅供参考"
            if r.get("basis") == "excluded":  # 尊我为王这类：写明原因，免得以为是助手没数据
                label = NODATA_NOTE
            if r.get("thin") == "too_few":
                label = "样本太少 · 已重随" if r.get("rerolled") else "样本太少 · 建议刷新"
            lines = []
            if r.get("score") is not None:
                s = f"{r['score']:+.1f}"
                if show_win and recommend.win_text(r):
                    s += " · " + recommend.win_text(r)
                lines.append(s)
            meta = []
            if r.get("rarity") and r.get("rank"):
                metric = "胜率" if r.get("rank_basis") == "hero_rarity_win_rate" else ""
                meta.append(f"{RARITY_CN.get(r['rarity'], '')}{metric}第{r['rank']}/{r.get('rank_total') or '?'}")
            if r.get("tier"):
                meta.append(f"{r['tier']}级")
            if r.get("basis") == "tier_only":
                meta.append("按官方层级")
            if r.get("basis") == "pbe" and r.get("pbe_games"):  # 新海克斯先用测试服数据：直接给局数和胜率，看得出高低
                meta.append(f"测试服 {r['pbe_games']} 局 胜率{_pct(r['pbe_win'])}")
            if r.get("thin") == "few" or r.get("sample_warning") and r.get("thin") != "too_few":
                meta.insert(0, "样本偏少")
            if not ev.get("hero_id"):  # 只在浮窗里写的话进游戏 5 秒就收起，玩家常常不知道是按全英雄算的
                meta.insert(0, "未识别英雄 · 按全英雄数据")
            if meta:
                lines.append(" · ".join(meta))
            if r.get("reroll_alt_hint"):
                lines.append(str(r["reroll_alt_hint"]))
            if r.get("crit_warning"):
                lines.append(str(r["crit_warning"]))
            # 基准目标宽：严格对齐卡片标题框宽（不横向撑出三选一卡片外，把版本说明折行向上展开到卡片上半空白区）
            base_w = max(170.0, x1 - x0, fm_big.horizontalAdvance(label) + 20)
            pc = r.get("patch_change")
            if isinstance(pc, dict) and pc.get("badge"):
                icon = {"nerf": "⚠", "buff": "▲", "new": "✦"}.get(str(pc.get("direction") or ""), "◆")
                short_txt = str(pc.get("short") or "").strip()
                lag_tag = " · 数据延迟" if pc.get("stats_lag") else ""
                if pc.get("direction") == "new":
                    lines.append(f"{icon} {pc['badge']}海克斯{lag_tag}")
                else:
                    head_ln = f"{icon} {pc['badge']}{lag_tag}"
                    if short_txt:
                        one_line = f"{icon} {pc['badge']}：{short_txt}{lag_tag}"
                        if fm_small.horizontalAdvance(one_line) <= base_w - 16:
                            lines.append(one_line)
                        else:
                            lines.append(head_ln)
                            # 按像素宽度自动折行（最多 2 行，充分利用卡片上半空白区域且绝不横向撑爆）
                            avail = max(140.0, base_w - 16)
                            rem = short_txt
                            wrapped: list[str] = []
                            while rem and len(wrapped) < 2:
                                if fm_small.horizontalAdvance(rem) <= avail:
                                    wrapped.append(rem)
                                    rem = ""
                                    break
                                cut = len(rem)
                                while cut > 4 and fm_small.horizontalAdvance(rem[:cut]) > avail:
                                    cut -= 1
                                if len(wrapped) == 1:
                                    # 第 2 行仍放不下时末尾带省略号
                                    while cut > 4 and fm_small.horizontalAdvance(rem[:cut] + "…") > avail:
                                        cut -= 1
                                    wrapped.append(rem[:cut] + "…")
                                    rem = ""
                                else:
                                    wrapped.append(rem[:cut])
                                    rem = rem[cut:].lstrip()
                            for wln in wrapped:
                                lines.append(f"↳ {wln}")
                    else:
                        lines.append(head_ln)
            # 标题框只是标题文字那么宽（还没校准时）：普通行按字撑开，但版本说明折行行绝不把框横向撑宽
            w = max(base_w,
                    max((fm_small.horizontalAdvance(ln[2:] if ln.startswith("↳ ") else ln) for ln in lines), default=0) + 16)
            h = 30 + 18 * len(lines)
            yc = ((box[1] + box[3]) / 2 - oy) / unit
            items.append((r, label, color, lines, cx, w, h, y0, yc))
        result = []
        for r, label, color, lines, cx, w, h, y0, yc in items:
            if below:  # 描述文字下面、卡片底边上面那块空白
                rect = QRect(int(cx - w / 2), int(yc + BOTTOM_EDGE - h), int(w), int(h))
            else:  # 默认放在标题正上方（压在海克斯图标下半部分）：不挡名字、描述和下方的刷新按钮
                # 标题校准框上下各留了约 2/9 框高的空白；利用上侧空白下移，露出图标下方的技能键。
                # 保留 4 个基准像素的文字间距，小标题框不强行下移到文字里。
                title_pad = (boxes[r["index"]][3] - boxes[r["index"]][1]) / unit * 2 / 9
                shift = min(12.0, max(0.0, title_pad)) if offer.get("padded") else 0.0
                rect = QRect(int(cx - w / 2), int(y0 - 4 + shift - h), int(w), int(h))
            hint = r.get("item_hint")
            hr = self._item_hint_rect(hint, cx, y0, yc, rect, below, snap.get("settings", {}).get("show_winrate", True)) if hint else None
            result.append((r, label, color, lines, rect, hr, cx, y0, yc))
        return result

    def paintEvent(self, _):
        snap = self.snapshot
        if not snap.get("evaluation") or not snap.get("offer"):
            win.set_drawn(type(self).__name__, [])
            return
        show_win = snap.get("settings", {}).get("show_winrate", True)
        below = snap.get("settings", {}).get("badge_position") == "bottom"
        unit = _unit(self.target_h)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(unit / self._scale(), unit / self._scale())
        f_big = QFont("Microsoft YaHei UI", 12, QFont.Bold)
        f_small = QFont("Microsoft YaHei UI", 9)
        fm_small = QFontMetrics(f_small, self)
        drawn = []
        animated = (not self.low_power_mode) and (self.frame_style != "classic")
        tx_shift = 4 if self.frame_style == "tactical" else 0
        for r, label, color, lines, rect, hr, cx, y0, yc in self._badge_layout(snap):
            drawn.append(rect)
            frame_styles.paint_augment_badge(
                p,
                rect,
                color,
                style=self.frame_style,
                verdict=str(r.get("verdict") or "ok"),
                alpha=226,
                phase=self._anim_phase,
                animated=animated,
            )
            p.setFont(f_big)
            p.setPen(color)
            p.drawText(QRect(rect.x() + tx_shift, rect.y() + 4, rect.width() - tx_shift, 24), Qt.AlignHCenter, label)
            p.setFont(f_small)
            last_patch_pen = QColor(225, 228, 235)
            for k, ln in enumerate(lines):
                if ln.startswith("⚠ "):
                    last_patch_pen = QColor(252, 165, 165)
                    p.setPen(last_patch_pen)
                elif ln.startswith("▲ "):
                    last_patch_pen = QColor(134, 239, 172)
                    p.setPen(last_patch_pen)
                elif ln.startswith("✦ "):
                    last_patch_pen = QColor(216, 180, 254)
                    p.setPen(last_patch_pen)
                elif ln.startswith("◆ "):
                    last_patch_pen = QColor(253, 224, 71)
                    p.setPen(last_patch_pen)
                elif ln.startswith("↳ "):
                    p.setPen(last_patch_pen)
                else:
                    p.setPen(QColor(225, 228, 235))
                draw_ln = ln[2:] if ln.startswith("↳ ") else ln
                p.drawText(
                    QRect(rect.x() + 4 + tx_shift, rect.y() + 28 + 18 * k, rect.width() - 8 - tx_shift, 18),
                    Qt.AlignHCenter,
                    draw_ln,
                )
            hint = r.get("item_hint")
            if hint:
                self._paint_item_hint(p, hint, hr, fm_small, show_win)
                drawn.append(hr)
        p.end()
        self._publish(drawn, unit)

    @staticmethod
    def _item_hint_label(row):
        style = row.get("style")
        return f"{style} · {row['name']}" if style and style != "不拆" else row["name"]

    @staticmethod
    def _item_hint_stat(row, hint, show_win):
        """装备右侧那段数字：默认只有相对英雄基准的加减，其余字段由数据决定。"""
        parts = ["样本偏少"] if row.get("low_sample") else []
        if show_win and row.get("win") is not None:
            if hint.get("show_rate", True) is True:
                parts.append(f"胜率 {_pct(row['win'])}")
            if row.get("delta") is not None:
                parts.append(f"{round(row['delta'], 1) or 0.0:+.1f}")  # or 0.0：避免显示 -0.0
        if hint.get("show_pick_rate") is True and row.get("pick") is not None:
            parts.append(f"选取 {'<1%' if row['pick'] < 0.01 else f'{row['pick'] * 100:.0f}%'}")
        if hint.get("show_sample_size") is True and row.get("games"):
            parts.append(f"{row['games']:,}局")
        return " · ".join(parts)

    def _item_hint_rect(self, hint, cx, y0, yc, badge, badge_below, show_win=True):
        """命运之武器的装备提示：大小只包住内容，不盖说明文字。
        标签在标题上方时，提示放卡片底部空白处；标签在底部时，那块空白放不下，提示改放标题上方的图标区域。"""
        title_bottom = int(2 * yc - y0 + 4)  # 标题框下沿
        bottom = badge.y() - 6 if badge_below else int(yc + BOTTOM_EDGE - 8)
        fm = QFontMetrics(QFont("Microsoft YaHei UI", 9), self)
        rows = hint["items"][:3]
        if not rows:  # 没有够格的装备：说明照常显示，只在底部写一行
            width = min(badge.width(), fm.horizontalAdvance(hint.get("note") or "") + 2 * HINT_PAD)
            return QRect(int(cx - width / 2), bottom - HINT_NOTE_H, width, HINT_NOTE_H)
        widest = max(fm.horizontalAdvance(hint_title(hint)), *(
            HINT_ICON + 6 + fm.horizontalAdvance(self._item_hint_label(row)) + 12 + fm.horizontalAdvance(self._item_hint_stat(row, hint, show_win))
            for row in rows))
        width = min(badge.width(), widest + 2 * HINT_PAD)
        height = HINT_HEAD_H + HINT_ROW_H * len(rows) + 4
        top = int(y0 - 4 - height) if badge_below else max(title_bottom, bottom - height)
        return QRect(int(cx - width / 2), top, width, height)

    def _paint_item_hint(self, p, hint, rect, fm, show_win):
        p.setPen(Qt.NoPen)
        p.setBrush(HINT_BG)
        p.drawRoundedRect(rect, 6, 6)
        rows = hint["items"][:3]
        if not rows:
            p.setPen(QColor(170, 176, 190))
            p.drawText(rect, Qt.AlignCenter, hint.get("note") or "")
            return
        x, width = rect.x() + HINT_PAD, rect.width() - 2 * HINT_PAD
        p.setPen(QColor(231, 195, 90))
        p.drawText(QRect(x, rect.y() + 4, width, 18), Qt.AlignLeft, hint_title(hint))
        row_h = min(HINT_ROW_H, (rect.height() - HINT_HEAD_H - 4) // len(rows))
        for i, row in enumerate(rows):
            y = rect.y() + HINT_HEAD_H + i * row_h
            size = min(HINT_ICON, row_h - 4)
            path = self.icons.local("item", row["item"], row.get("icon")) if self.icons else None
            image = QPixmap(path) if path else QPixmap()
            if not image.isNull():
                p.drawPixmap(QRect(x, y, size, size), image)
            text_x = x + size + 6
            text_w = x + width - text_x
            stat = self._item_hint_stat(row, hint, show_win)
            # 非整数缩放字体（macOS/Linux 回退字体）的 horizontalAdvance 可能比实际渲染窄 1px，留 2px 余量避免 elidedText 截断末尾字符
            stat_w = min(max(fm.horizontalAdvance(stat), fm.boundingRect(stat).width()) + 2, text_w) if stat else 0
            p.setPen(QColor(240, 240, 245))
            name_w = max(0, text_w - stat_w - 12)
            p.drawText(QRect(text_x, y + 2, name_w, 18), Qt.AlignLeft,
                       fm.elidedText(self._item_hint_label(row), Qt.ElideRight, name_w))
            delta = row.get("delta") if show_win else None
            p.setPen(QColor(190, 196, 208) if delta is None or round(delta, 1) == 0
                     else QColor(95, 211, 141) if delta > 0 else QColor(255, 122, 107))
            p.drawText(QRect(x + width - stat_w, y + 2, stat_w, 18), Qt.AlignRight,
                       fm.elidedText(stat, Qt.ElideRight, stat_w))


GRADE_COLOR = {"S": QColor(240, 200, 90), "A": QColor(95, 211, 141), "B": QColor(98, 168, 255),
               "C": QColor(200, 204, 214), "D": QColor(255, 122, 107)}


def win_color(win) -> QColor:
    if win is None:
        return QColor(150, 150, 150)
    if win >= 0.53:
        return QColor(95, 211, 141)
    if win >= 0.50:
        return QColor(98, 168, 255)
    if win >= 0.48:
        return QColor(225, 228, 235)
    return QColor(255, 122, 107)


def champ_select_summary(cs: dict, show_win: bool = True) -> str:
    """浮窗/主界面用的一行汇总：待选栏按胜率排序，和自己当前英雄比较。"""
    mine = next((t for t in cs.get("team") or [] if t["hero_id"] == cs.get("mine")), None)
    my_win = (mine or {}).get("win")
    bench = sorted(cs.get("bench") or [], key=lambda b: -(b.get("win") or 0))
    items = []
    for b in bench:
        txt = f"{b.get('name') or b['hero_id']} {b.get('grade') or ''}"
        if show_win and b.get("win") is not None:
            txt += f" {_pct(b['win'])}"
        if my_win is not None and b.get("win") is not None and b["win"] > my_win:
            txt = f"<b style='color:#5fd38d'>{txt} ↑{(b['win'] - my_win) * 100:.1f}</b>"
        items.append(txt)
    comp = cs.get("team_comp") or {}
    comp_banner = comp.get("banner_text") or comp.get("summary") or ""
    if cs.get("cards"):
        cards = sorted(cs["cards"], key=lambda c: -(c.get("win") or 0))
        res = "开局选英雄：" + "、".join(
            f"{c.get('name') or c['hero_id']} {c.get('grade') or ''}{' ' + _pct(c.get('win')) if show_win else ''}"
            for c in cards)
        if comp_banner:
            col = "#fbbf24" if comp.get("issues") else "#4ade80"
            res += f"<br><span style='color:{col}'><b>{escape(comp_banner)}</b></span>"
        return res
    head = "待选栏"
    if mine:
        head += f"（你：{mine.get('name')} {mine.get('grade') or ''}{' ' + _pct(my_win) if show_win else ''}）"
    res = f"{head}：" + "、".join(items)
    if comp_banner:
        col = "#fbbf24" if comp.get("issues") else "#4ade80"
        res += f"<br><span style='color:{col}'><b>{escape(comp_banner)}</b></span>"
    return res


class ChampSelectLayer(_Layer):
    """选英雄界面：在预选栏和我方每个英雄头像旁标评级（国服排名换算 S–D）与胜率；
    预选栏里胜率比自己当前英雄高的标绿，最高的那个加金框（值得换）。
    覆盖客户端窗口，对鼠标完全透明，不挡点击。"""

    name = "选英雄标注"

    def __init__(self):
        super().__init__()
        self.cs: dict | None = None
        self.show_win = True

    def update_from(self, snap: dict, rect, hwnd: int = 0) -> None:
        cs = snap.get("champ_select")
        if not cs or rect is None:
            self.cs = None
            self.hide()
            return
        self.show_win = snap.get("settings", {}).get("show_winrate", True)
        self._place(rect, hwnd)
        if cs != self.cs:
            self.cs = cs
            self.update()

    def paintEvent(self, _):
        cs = self.cs
        if not cs:
            win.set_drawn(type(self).__name__, [])
            return
        drawn = []
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        dpr = self._scale()
        bench = cs.get("bench") or []
        mine = next((t for t in cs.get("team") or [] if t["hero_id"] == cs.get("mine")), None)
        my_win = (mine or {}).get("win")
        better = [b for b in bench if b.get("win") is not None and my_win is not None and b["win"] > my_win]
        best = max(better, key=lambda b: b["win"]) if better else None
        comp_obj = cs.get("team_comp") or {}
        comp_picks = {
            str(pk["hero_id"]): str(pk.get("reason") or "补位")
            for pk in (comp_obj.get("bench_picks") or ())
            if isinstance(pk, dict) and pk.get("hero_id")
        }
        card_picks = {
            str(pk["hero_id"]): str(pk.get("reason") or "补位")
            for pk in (comp_obj.get("card_picks") or ())
            if isinstance(pk, dict) and pk.get("hero_id")
        }
        # 开局英雄卡：胜率最高的那张加金框
        cards = [c for c in cs.get("cards") or [] if c.get("win") is not None]
        best_card = max(cards, key=lambda c: c["win"]) if len(cards) >= 2 else None
        ox, oy = self.origin.x(), self.origin.y()
        bench_bottom_max = 0.0
        bench_x_min = float(self.width())
        bench_x_max = 0.0
        team_card_right_max = 0.0
        # 选人队友战绩匹配表（优先按 LCU champion_id 精确对应到左侧对应英雄位，兜底按顺序匹配）
        raw_mates = [m for m in (cs.get("teammates") or ()) if isinstance(m, dict)]
        mates_by_cid: dict[str, dict] = {}
        fallback_mates: list[dict] = []
        for m in raw_mates:
            cid = str(m.get("champion_id") or "").strip()
            if cid and cid not in mates_by_cid:
                mates_by_cid[cid] = m
            else:
                fallback_mates.append(m)
        used_mate_ids: set[int] = set()
        fb_cursor = 0
        for kind in ("cards", "bench", "team"):
            for s in cs.get(kind) or []:
                x0, y0, x1, y1 = ((s["box"][0] - ox) / dpr, (s["box"][1] - oy) / dpr,
                                  (s["box"][2] - ox) / dpr, (s["box"][3] - oy) / dpr)
                pw = x1 - x0
                # 字号跟头像大小走：不同分辨率、缩放比例、客户端尺寸下比例一致
                px = max(9, int(pw * {"bench": 0.24, "team": 0.21, "cards": 0.1}[kind]))
                big = QFont("Microsoft YaHei UI")
                big.setPixelSize(px)
                big.setBold(True)
                small = QFont("Microsoft YaHei UI")
                small.setPixelSize(max(9, int(px * 0.85)))
                win = s.get("win")
                win_txt = _pct(win) if self.show_win else ""
                grade = s.get("grade") or ""
                if kind == "bench":
                    fill_reason = comp_picks.get(str(s.get("hero_id") or ""))
                    color = QColor(95, 211, 141) if s in better else (QColor(56, 189, 248) if fill_reason else QColor(215, 218, 226))
                    r = QRect(int(x0 - 4), int(y1 + 2), int(pw + 8), int(px * (2.55 if fill_reason else 1.45)))
                    bench_bottom_max = max(bench_bottom_max, float(r.bottom()))
                    bench_x_min = min(bench_x_min, float(x0))
                    bench_x_max = max(bench_x_max, float(x1))
                elif kind == "cards":  # 卡片正下方
                    color = win_color(win)
                    r = QRect(int(x0 + pw * 0.07), int(y1 + 6), int(pw * 0.86), int(px * 3.0))
                else:
                    color = win_color(win)
                    r = QRect(int(x1 + pw * 1.9), int((y0 + y1) / 2 - px * 1.5), int(pw * 1.2), int(px * 3.0))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(10, 12, 16, 225))
                p.drawRoundedRect(r, 4, 4)
                drawn.append(r)
                if s is best or s is best_card:
                    gold = QPen(QColor(240, 200, 90), 2)
                    p.setPen(gold)
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 4, 4)
                    frame = QRect(int(x0) - 2, int(y0) - 2, int(pw) + 4, int(y1 - y0) + 4)
                    p.drawRect(frame)
                    # 金框只登记四条边（中间是头像，识别要看）
                    drawn += [QRect(frame.x(), frame.y(), frame.width(), 2), QRect(frame.x(), frame.bottom() - 1, frame.width(), 2),
                              QRect(frame.x(), frame.y(), 2, frame.height()), QRect(frame.right() - 1, frame.y(), 2, frame.height())]
                line = QRect(r.x(), r.y() + (int(px * 0.15) if kind != "bench" else 0), r.width(), int(px * 1.45))
                # 第一行：评级字母（按评级着色）+ 胜率
                fm_w = QFontMetrics(big)
                gap = fm_w.horizontalAdvance(" ")
                tw = fm_w.horizontalAdvance(grade) + (gap if grade and win_txt else 0) + fm_w.horizontalAdvance(win_txt)
                x = line.x() + (line.width() - tw) / 2
                p.setFont(big)
                if grade:
                    p.setPen(GRADE_COLOR.get(grade, QColor(200, 200, 200)))
                    p.drawText(QRect(int(x), line.y(), fm_w.horizontalAdvance(grade) + 2, line.height()),
                               Qt.AlignVCenter | Qt.AlignLeft, grade)
                    x += fm_w.horizontalAdvance(grade) + gap
                if win_txt:
                    p.setPen(color)
                    p.drawText(QRect(int(x), line.y(), fm_w.horizontalAdvance(win_txt) + 2, line.height()),
                               Qt.AlignVCenter | Qt.AlignLeft, win_txt)
                if kind == "bench":
                    fill_reason = comp_picks.get(str(s.get("hero_id") or ""))
                    if fill_reason:
                        if s is not best:
                            cyan = QPen(QColor(56, 189, 248), 2)
                            p.setPen(cyan)
                            p.setBrush(Qt.NoBrush)
                            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 4, 4)
                        p.setFont(small)
                        p.setPen(QColor(56, 189, 248))
                        p.drawText(QRect(r.x(), line.bottom() - 1, r.width(), r.bottom() - line.bottom() + 1),
                                   Qt.AlignHCenter | Qt.AlignTop, f"★ {fill_reason}")
                elif kind == "team":
                    is_me = s["hero_id"] == cs.get("mine")
                    sub = f"第{s['rank']}/{s.get('total') or '?'}" if s.get("rank") else ""
                    p.setFont(small)
                    p.setPen(QColor(240, 200, 90) if is_me else QColor(170, 176, 190))
                    p.drawText(QRect(r.x(), line.bottom(), r.width(), r.bottom() - line.bottom()),
                               Qt.AlignHCenter | Qt.AlignTop, ("我 · " if is_me else "") + sub)
                    if not is_me and raw_mates:
                        mate = mates_by_cid.get(str(s.get("hero_id") or ""))
                        if mate is not None and id(mate) in used_mate_ids:
                            mate = None
                        if mate is None and fb_cursor < len(fallback_mates):
                            mate = fallback_mates[fb_cursor]
                            fb_cursor += 1
                        if mate is not None:
                            used_mate_ids.add(id(mate))
                            msum = mate.get("summary") if isinstance(mate.get("summary"), dict) else None
                            malert = mate.get("alert") if isinstance(mate.get("alert"), dict) else None
                            if msum or malert or mate.get("tag") or mate.get("history_status") == "unavailable":
                                line1_parts: list[str] = []
                                if malert:
                                    line1_parts.append(str(malert.get("badge") or "⚠"))
                                elif mate.get("tag"):
                                    line1_parts.append(f"[{mate['tag']}]")
                                if msum:
                                    gm = msum.get("games")
                                    wr_v = msum.get("win_rate")
                                    kda_v = msum.get("kda")
                                    if wr_v is not None:
                                        line1_parts.append(f"近{gm}场 {wr_v * 100:.0f}%" if gm else f"胜率 {wr_v * 100:.0f}%")
                                    elif gm:
                                        line1_parts.append(f"近{gm}场")
                                    if kda_v is not None:
                                        line1_parts.append(f"KDA {kda_v:.1f}")
                                elif mate.get("history_status") == "unavailable":
                                    line1_parts.append("跨区/隐藏战绩")
                                top_h = (msum or {}).get("top_heroes") or []
                                line1 = " · ".join(line1_parts) if line1_parts else str(mate.get("raw_name") or "")
                                line2 = ("常用: " + "/".join(top_h[:3])) if top_h else str(mate.get("raw_name") or "")
                                mf = QFont("Microsoft YaHei UI")
                                mf.setPixelSize(max(9, int(px * 0.86)))
                                mf.setBold(True)
                                mf2 = QFont("Microsoft YaHei UI")
                                mf2.setPixelSize(max(9, int(px * 0.78)))
                                fm1, fm2 = QFontMetrics(mf), QFontMetrics(mf2)
                                pad_m = 6
                                max_mw = max(110, min(int(pw * 3.8), self.width() - (r.right() + 14)))
                                if max_mw >= 90:
                                    mw = min(max_mw, max(fm1.horizontalAdvance(line1), fm2.horizontalAdvance(line2)) + pad_m * 2)
                                    mr = QRect(r.right() + 6, r.y(), mw, r.height())
                                    team_card_right_max = max(team_card_right_max, float(mr.right()))
                                    if malert and malert.get("level") == "high":
                                        m_border = QColor(248, 113, 113, 235)
                                        m_col1 = QColor(254, 202, 202)
                                    elif malert:
                                        m_border = QColor(251, 191, 36, 220)
                                        m_col1 = QColor(253, 230, 138)
                                    elif msum and isinstance(msum.get("win_rate"), (int, float)) and msum["win_rate"] >= 0.55:
                                        m_border = QColor(74, 222, 128, 195)
                                        m_col1 = QColor(134, 239, 172)
                                    else:
                                        m_border = QColor(148, 163, 184, 145)
                                        m_col1 = QColor(226, 232, 240)
                                    p.setPen(QPen(m_border, 1.2))
                                    p.setBrush(QColor(12, 16, 24, 228))
                                    p.drawRoundedRect(mr, 4, 4)
                                    drawn.append(mr)
                                    half_h = mr.height() // 2
                                    p.setFont(mf)
                                    p.setPen(m_col1)
                                    p.drawText(
                                        QRect(mr.x() + pad_m, mr.y() + 1, mr.width() - pad_m * 2, half_h),
                                        Qt.AlignVCenter | Qt.AlignLeft,
                                        fm1.elidedText(line1, Qt.ElideRight, mr.width() - pad_m * 2),
                                    )
                                    p.setFont(mf2)
                                    p.setPen(QColor(180, 190, 208))
                                    p.drawText(
                                        QRect(mr.x() + pad_m, mr.y() + half_h, mr.width() - pad_m * 2, mr.height() - half_h),
                                        Qt.AlignVCenter | Qt.AlignLeft,
                                        fm2.elidedText(line2, Qt.ElideRight, mr.width() - pad_m * 2),
                                    )
                elif kind == "cards":
                    card_fill = card_picks.get(str(s.get("hero_id") or ""))
                    if card_fill and s is not best_card:
                        cyan = QPen(QColor(56, 189, 248), 2)
                        p.setPen(cyan)
                        p.setBrush(Qt.NoBrush)
                        p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 4, 4)
                    sub = f"胜率第{s['rank']}/{s.get('total') or '?'}" if s.get("rank") else ""
                    if card_fill and s is best_card:
                        card_sub = f"★ 推荐·{card_fill}"
                        sub_col = QColor(240, 200, 90)
                    elif card_fill:
                        card_sub = f"★ {card_fill}"
                        sub_col = QColor(56, 189, 248)
                    elif s is best_card:
                        card_sub = "★ 推荐"
                        sub_col = QColor(240, 200, 90)
                    else:
                        card_sub = sub
                        sub_col = QColor(170, 176, 190)
                    p.setFont(small)
                    p.setPen(sub_col)
                    p.drawText(QRect(r.x(), line.bottom(), r.width(), r.bottom() - line.bottom()),
                               Qt.AlignHCenter | Qt.AlignTop, card_sub)

        # 选人界面顶部阵容诊断横幅：直接展示我方阵容构成短板（全射手/全法师/缺前排等）与备选补位推荐
        banner_txt = str(comp_obj.get("banner_text") or comp_obj.get("summary") or "").strip()
        next_banner_y = int(bench_bottom_max + 8) if bench_bottom_max > 0 else int(self.height() * 0.13)
        if banner_txt and not cs.get("cards") and self.width() > 240 and self.height() > 160:
            has_issue = bool(comp_obj.get("issues"))
            bf = QFont("Microsoft YaHei UI")
            bpx = max(11, min(15, int(self.height() * 0.0145)))
            bf.setPixelSize(bpx)
            bf.setBold(True)
            fm_b = QFontMetrics(bf)
            pad_x, pad_y = 14, 6
            max_w = max(240, int(self.width() * 0.62))
            elided = fm_b.elidedText(banner_txt, Qt.ElideRight, max_w - pad_x * 2)
            bw = min(max_w, fm_b.horizontalAdvance(elided) + pad_x * 2)
            bh = fm_b.height() + pad_y * 2
            if bench_x_max > bench_x_min:
                cx = (bench_x_min + bench_x_max) / 2.0
            else:
                cx = self.width() / 2.0
            bx = max(12, min(self.width() - bw - 12, int(cx - bw / 2.0)))
            by = max(8, min(self.height() - bh - 8, next_banner_y))
            br = QRect(bx, by, bw, bh)
            p.setPen(QPen(QColor(251, 191, 36, 225) if has_issue else QColor(74, 222, 128, 175), 1.5))
            p.setBrush(QColor(12, 16, 24, 232))
            p.drawRoundedRect(br, 8, 8)
            p.setFont(bf)
            p.setPen(QColor(253, 224, 71) if has_issue else QColor(134, 239, 172))
            p.drawText(br, Qt.AlignCenter, elided)
            drawn.append(br)
            next_banner_y = br.bottom() + 6

        # 选人界面顶部「避坑重逢 / 低胜率秒退预警」红色横幅（进局前第一时间醒目提示）
        from .. import teammate_profile as _tp
        dodge_txt = _tp.dodge_banner_text(cs.get("teammates"))
        if dodge_txt and self.width() > 240 and self.height() > 160:
            is_severe = dodge_txt.startswith("🚨")
            df = QFont("Microsoft YaHei UI")
            dpx = max(12, min(16, int(self.height() * 0.0155)))
            df.setPixelSize(dpx)
            df.setBold(True)
            fm_d = QFontMetrics(df)
            pad_x, pad_y = 16, 7
            max_w = max(260, int(self.width() * 0.68))
            elided_d = fm_d.elidedText(dodge_txt, Qt.ElideRight, max_w - pad_x * 2)
            dw = min(max_w, fm_d.horizontalAdvance(elided_d) + pad_x * 2)
            dh = fm_d.height() + pad_y * 2
            min_dx = int(team_card_right_max + 10) if team_card_right_max > 0 else 12
            if min_dx + dw > self.width() - 12:
                dw = max(200, self.width() - min_dx - 12)
                elided_d = fm_d.elidedText(dodge_txt, Qt.ElideRight, dw - pad_x * 2)
            dx = max(min_dx, min(self.width() - dw - 12, int((self.width() - dw) / 2.0)))
            dy = max(8, min(self.height() - dh - 8, next_banner_y))
            dr = QRect(dx, dy, dw, dh)
            p.setPen(QPen(QColor(248, 113, 113, 245) if is_severe else QColor(251, 191, 36, 230), 2.0))
            p.setBrush(QColor(56, 12, 18, 242) if is_severe else QColor(42, 26, 10, 236))
            p.drawRoundedRect(dr, 8, 8)
            p.setFont(df)
            p.setPen(QColor(254, 202, 202) if is_severe else QColor(253, 230, 138))
            p.drawText(dr, Qt.AlignCenter, elided_d)
            drawn.append(dr)
        p.end()
        self._publish(drawn, dpr)


class ShopLayer(_Layer):
    """模块 B：局内商店装备框选层。

    在识别到的商店装备格子外围画框并标核心顺位（#1–#3）、单件选取率/胜率；
    敌方阵容规则命中的装备以琥珀框标明「规则」，与统计蓝/绿框严格区分。
    图标中心不登记遮罩，保证 ItemIconBank 可持续稳定读取。
    """

    name = "商店框选"

    def __init__(self):
        super().__init__()
        self.shop: dict | None = None
        self.show_win = True
        self.bg_alpha = 218
        self.frame_style: str = frame_styles.DEFAULT_FRAME_STYLE
        self.low_power_mode: bool = False
        self._anim_phase: float = 0.0
        self._anim_t0: float = time.monotonic()
        self._has_hot_slot: bool = False
        self._last_sig = None
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._on_anim_tick)

    def hideEvent(self, e):
        self._anim_timer.stop()
        self._has_hot_slot = False
        self._last_sig = None
        super().hideEvent(e)

    def _sync_anim_timer(self) -> None:
        want = (
            self.isVisible()
            and not self.low_power_mode
            and self.frame_style != "classic"
            and self._has_hot_slot
        )
        if want:
            if not self._anim_timer.isActive():
                self._anim_t0 = time.monotonic()
                self._anim_timer.start()
        elif self._anim_timer.isActive():
            self._anim_timer.stop()

    def _on_anim_tick(self) -> None:
        if (
            not self.isVisible()
            or self.low_power_mode
            or self.frame_style == "classic"
            or not self.shop
            or not self._has_hot_slot
        ):
            self._anim_timer.stop()
            return
        self._anim_phase = ((time.monotonic() - self._anim_t0) * 0.45) % 1.0
        self.update()

    def update_from(self, snap: dict, rect, hwnd: int = 0) -> None:
        settings = snap.get("settings") or {}
        shop = snap.get("shop")
        if (
            not settings.get("shop_overlay", True)
            or not isinstance(shop, dict)
            or not shop.get("open")
            or not shop.get("slots")
            or rect is None
        ):
            self._anim_timer.stop()
            self._has_hot_slot = False
            self._last_sig = None
            self.shop = None
            self.hide()
            return
        self.show_win = settings.get("show_winrate", True)
        self.frame_style = frame_styles.normalize_frame_style(settings.get("frame_style"))
        self.low_power_mode = bool(settings.get("low_power_mode", False))
        opacity = int(settings.get("overlay_opacity", 85))
        self.bg_alpha = max(100, min(255, int(round(opacity * 2.55))))
        self._place(rect, hwnd)
        self._has_hot_slot = any(
            isinstance(s, dict)
            and not s.get("skipped")
            and not s.get("owned")
            and (s.get("is_next") or s.get("is_starter") or s.get("source") == "rule")
            for s in (shop.get("slots") or ())
        ) or bool(isinstance(shop.get("nav_hint"), dict) and shop["nav_hint"].get("target_box"))
        # 忽略每 240ms 变化的 timing_ms，避免画面无变化时触发无意义重绘引起视觉微闪
        cur_sig = (self.frame_style, self.low_power_mode, {k: v for k, v in shop.items() if k != "timing_ms"})
        if cur_sig != self._last_sig:
            self._last_sig = cur_sig
            self.shop = shop
            self.update()
        self._sync_anim_timer()

    @staticmethod
    def _counter_badge(slot: dict) -> str:
        """将海克斯联动或敌方针对规则转成玩家一眼能懂的短标签（替代原先晦涩的「规则」字样）。"""
        rid = str(slot.get("rule_id") or "")
        if rid.startswith("augment_"):
            if slot.get("badge_label"):
                return str(slot["badge_label"])
            if rid.endswith("_3081"):
                return "命运武器"
            if rid.endswith("_1152"):
                return "钢化你心"
            reason = str(slot.get("rule_reason") or "")
            head = reason.split("：", 1)[0].split(":", 1)[0].strip()
            if 2 <= len(head) <= 5:
                return head
            return "海克斯联动"
        by_id = {
            "enemy_heal_heavy": "针对·重伤",
            "enemy_shield_heavy": "针对·破盾",
            "enemy_fed_ap": "针对·魔抗",
            "enemy_ap_heavy": "针对·魔抗",
            "enemy_fed_ad": "针对·护甲",
            "enemy_ad_heavy": "针对·护甲",
            "enemy_crit_as": "针对·抗暴",
            "enemy_tank_heavy": "针对·打肉",
        }
        if rid in by_id:
            return by_id[rid]
        reason = str(slot.get("rule_reason") or "")
        for kw, lbl in (
            ("重伤", "针对·重伤"),
            ("回血", "针对·重伤"),
            ("吸血", "针对·重伤"),
            ("破盾", "针对·破盾"),
            ("护盾", "针对·破盾"),
            ("魔抗", "针对·魔抗"),
            ("法伤", "针对·魔抗"),
            ("法师", "针对·魔抗"),
            ("护甲", "针对·护甲"),
            ("物理", "针对·护甲"),
            ("暴击", "针对·抗暴"),
            ("坦", "针对·打肉"),
            ("穿透", "针对·打肉"),
            ("保命", "针对·保命"),
        ):
            if kw in reason:
                return lbl
        return "针对装"

    def paintEvent(self, _):
        shop = self.shop
        if not shop or not shop.get("slots"):
            win.set_drawn(type(self).__name__, [])
            return
        drawn = []
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        dpr = self._scale()
        ox, oy = self.origin.x(), self.origin.y()
        build_stage = shop.get("build_stage") or ""
        animated = (not self.low_power_mode) and (self.frame_style != "classic")
        for slot_idx, s in enumerate(shop.get("slots") or ()):
            box = s.get("box")
            if not box or len(box) != 4:
                continue
            x0, y0, x1, y1 = ((box[0] - ox) / dpr, (box[1] - oy) / dpr,
                              (box[2] - ox) / dpr, (box[3] - oy) / dpr)
            pw, ph = x1 - x0, y1 - y0
            if s.get("skipped"):
                continue
            is_owned = bool(s.get("owned"))
            is_starter = bool(s.get("is_starter")) and not is_owned
            is_next = bool(s.get("is_next")) and not is_owned
            is_comp = bool(s.get("is_component")) and not is_owned
            is_rule = s.get("source") == "rule" and not is_owned
            order = s.get("order")
            pick = s.get("pick")
            show_late_pick = pick is not None and pick >= 0.25 and build_stage != "start"
            # 仅框选当前阶段有推荐价值的装备（出门装 / 下一件 / 合成件 / 核心前 3 件 / 规则推荐 / 常出后续 / 已购）
            if not (is_starter or is_next or is_comp or is_rule or order is not None or is_owned or show_late_pick):
                continue
            if is_owned:
                border = QColor(96, 165, 250, 180)
                badge_txt = "已购"
            elif is_starter:
                border = QColor(74, 222, 128)
                badge_txt = "出门"
            elif is_next:
                border = QColor(74, 222, 128)
                ord_cn = {1: "#1 首件", 2: "#2 次件", 3: "#3 三件"}
                badge_txt = ord_cn.get(order, f"#{order} 推荐" if order else "推荐")
            elif is_comp:
                border = QColor(56, 189, 248)
                badge_txt = "合成件"
            elif is_rule:
                is_aug = str(s.get("rule_id") or "").startswith("augment_")
                border = QColor(192, 132, 252) if is_aug else QColor(251, 191, 36)
                badge_txt = self._counter_badge(s)
            elif order is not None:
                border = QColor(76, 163, 255)
                badge_txt = f"#{order}"
            else:
                border = QColor(76, 163, 255, 190)
                prefix = "后续" if build_stage == "late" else "选"
                badge_txt = f"{prefix}{int(round(pick * 100))}%"
            if not is_owned and s.get("crit_overflow"):
                if not (is_rule and str(s.get("rule_id") or "").startswith("augment_")):
                    border = QColor(245, 158, 11)
                badge_txt = f"{badge_txt}·暴击溢" if len(badge_txt) <= 4 else "⚠暴击溢出"
            frame = QRect(int(x0) - 2, int(y0) - 2, int(pw) + 4, int(ph) + 4)
            is_hot = (is_next or is_starter or is_rule) and not is_owned
            is_iridescent = is_next or (is_rule and str(s.get("rule_id") or "").startswith("augment_"))
            slot_phase = self._anim_phase + slot_idx * 0.14
            frame_styles.paint_shop_slot_frame(
                p,
                frame,
                border,
                style=self.frame_style,
                hot=is_hot,
                iridescent=is_iridescent,
                owned=is_owned,
                phase=slot_phase,
                animated=animated,
            )
            # 只把四条边框登记为遮罩，中心图标留给后续识别读取
            drawn += [
                QRect(frame.x(), frame.y(), frame.width(), 2),
                QRect(frame.x(), frame.bottom() - 1, frame.width(), 2),
                QRect(frame.x(), frame.y(), 2, frame.height()),
                QRect(frame.right() - 1, frame.y(), 2, frame.height()),
            ]
            px = max(9, int(pw * 0.22))
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(px)
            font.setBold(True)
            p.setFont(font)
            stat = ""
            if is_rule and self.show_win and s.get("win") is not None and badge_txt == "针对装":
                stat = f" {_pct(s['win'])}"
            elif order is not None and not is_next and pick is not None:
                stat = f" {int(round(pick * 100))}%"
            label = badge_txt + stat
            tag_rect = QRect(int(x0 - 6), int(y1 + 2), int(pw + 12), int(px * 1.55))
            frame_styles.paint_shop_tag_pill(
                p,
                tag_rect,
                border,
                style=self.frame_style,
                alpha=self.bg_alpha,
                hot=is_hot,
                owned=is_owned,
                phase=slot_phase,
                animated=animated,
            )
            p.setPen(border)
            p.drawText(tag_rect, Qt.AlignCenter, QFontMetrics(font).elidedText(label, Qt.ElideRight, tag_rect.width() - 4))
            drawn.append(tag_rect)

        # 若 #1 下一件推荐不在当前页，在商店顶栏弹出「←/→ 分类指引」并绿框高亮目标分类图标
        nav = shop.get("nav_hint")
        if isinstance(nav, dict) and nav.get("text"):
            guide_col = QColor(74, 222, 128)
            tbox = nav.get("target_box")
            if tbox and len(tbox) == 4:
                tx0, ty0, tx1, ty1 = ((tbox[0] - ox) / dpr, (tbox[1] - oy) / dpr,
                                      (tbox[2] - ox) / dpr, (tbox[3] - oy) / dpr)
                t_rect = QRect(int(tx0) - 3, int(ty0) - 3, int(tx1 - tx0) + 6, int(ty1 - ty0) + 6)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(74, 222, 128, 30))
                p.drawRoundedRect(t_rect, 6, 6)
                frame_styles.paint_shop_slot_frame(
                    p,
                    t_rect,
                    guide_col,
                    style=self.frame_style,
                    hot=True,
                    iridescent=True,
                    owned=False,
                    phase=self._anim_phase,
                    animated=animated,
                )
                drawn.append(t_rect)
            anchor = shop.get("anchor_px")
            if anchor and len(anchor) == 4:
                ax0, ay0, ax1, _ = ((anchor[0] - ox) / dpr, (anchor[1] - oy) / dpr,
                                    (anchor[2] - ox) / dpr, (anchor[3] - oy) / dpr)
                g_font = QFont("Microsoft YaHei UI")
                g_font.setPixelSize(max(11, int((ax1 - ax0) * 0.022)))
                g_font.setBold(True)
                p.setFont(g_font)
                g_txt = str(nav["text"])
                fm = QFontMetrics(g_font)
                bw = min(int(ax1 - ax0), fm.horizontalAdvance(g_txt) + 24)
                bh = int(g_font.pixelSize() * 1.9)
                bx = int((ax0 + ax1 - bw) / 2)
                by = max(4, int(ay0) - bh - 4)
                banner = QRect(bx, by, bw, bh)
                _paint_glass_card(
                    p,
                    banner,
                    radius=8,
                    border_color=guide_col,
                    border_width=1.5,
                    alpha=min(242, self.bg_alpha + 20),
                    glow=True,
                )
                p.setPen(guide_col)
                p.drawText(banner, Qt.AlignCenter, fm.elidedText(g_txt, Qt.ElideRight, bw - 12))
                drawn.append(banner)

        p.end()
        self._publish(drawn, dpr)


def client_badge(rect) -> tuple[int, int, int]:
    """客户端窗口（物理像素）→ 大厅图标的中心 x、y 和直径（物理像素）。
    客户端界面按窗口大小整体缩放，所以用 1280×720 下量的位置乘以「窗口高度 / 720」。"""
    ui = cloud.get().get("ui") or {}

    def num(key, default, lo, hi):
        v = ui.get(key, default)
        return v if isinstance(v, (int, float)) and lo <= v <= hi else default
    s = rect.height / 720
    right = num("client_badge_right", 60, 10, 400)
    top = num("client_badge_top", 53, 10, 300)
    size = num("client_badge_size", 26, 16, 60)
    return round(rect.right - right * s), round(rect.top + top * s), round(size * s)


class ControlPanel(QWidget):
    """右上角的小按钮 + 可展开详情。选英雄阶段跟随客户端窗口，进游戏后跟随游戏窗口。

    图标和详情是两个窗口（1.1.1）：以前放在一个窗口里，展开/收起时窗口在图标大小和 360 宽之间变，
    Qt 先按左边不动撑大、再摆回右对齐，中间约 30 毫秒图标跳到别处（231 逐帧采样实测），玩家看到图标闪一下。
    现在图标窗口大小、位置都不因展开收起而变，详情窗口贴在图标下面单独显示、隐藏。"""

    # 详情的背景（详情里的「背景」按钮，1.2.0）。Qt 把 8 位颜色读成 #AARRGGBB：1.1.9 起写的
    # #101318ee 实际是透明度 0x10（约 6%）的蓝色，详情几乎是透明的，玩家说看不清字。「透明」保持这个样子（1.1.9），
    # 半透明约 83%（Oil UI 墨石暗色卡片），不透明 100%
    PANEL_BG = {"standard": "#101318ee", "dark": "#d4111622", "solid": "#ff111622"}
    bg_picked = Signal(str)  # 详情里点了「背景」按钮：要换成的那档，主界面存设置、生效
    opacity_changed = Signal(int)  # 详情里拖动「透明度」滑块：25–100，持久化到设置
    pin_toggled = Signal(bool)  # 详情里切换「常驻浮球」：对局中不自动隐藏小圆球
    pin_panel_toggled = Signal(bool)  # 详情里切换「固定面板」：展开后常驻右上角不自动收起
    STYLE_BODY = ("QWidget#body{background:%s;border:none;border-radius:10px}"
                  "QFrame#ovCard{background:rgba(14,18,28,%d);border:1px solid rgba(96,165,250,%d);border-radius:8px}"
                  "QFrame#ovMate{background:rgba(18,32,52,%d);border:1px solid rgba(96,165,250,%d);border-radius:8px}"
                  "QLabel{color:#eef2f7;font:%dpx 'Microsoft YaHei UI'}"
                  "QLineEdit{background:rgba(11,15,23,230);color:#eef2f7;border:1px solid #334155;border-radius:6px;padding:4px 8px;font:%dpx 'Microsoft YaHei UI'}"
                  "QLineEdit:focus{border-color:#4ca3ff}"
                  "QPushButton{background:rgba(27,35,51,230);color:#e6edf7;border:1px solid #334155;border-radius:6px;padding:3px 9px;font:%dpx 'Microsoft YaHei UI'}"
                  "QPushButton:hover{border-color:#4ca3ff;background:#233047}"
                  "QPushButton[pill=\"true\"]{background:#1a2c44;color:#7ec0ff;border:1px solid #2b4870;border-radius:6px;padding:3px 9px;font-weight:600}"
                  "QPushButton[pill=\"true\"]:hover{background:#223a5c;border-color:#4ca3ff}"
                  "QSlider::groove:horizontal{height:4px;background:rgba(148,163,184,90);border-radius:2px}"
                  "QSlider::handle:horizontal{width:12px;height:12px;margin:-4px 0;border-radius:6px;background:#60a5fa}"
                  "QSlider::sub-page:horizontal{background:#60a5fa;border-radius:2px}")

    BTN_STYLE = ("QPushButton{background:#141822ee;color:#e7c35a;border:1px solid #3a4558;border-radius:%dpx}"
                 "QPushButton:hover{border-color:#4ca3ff}")

    def __init__(self, engine, corner: str = "top-right"):
        super().__init__()
        # 面板需要能输入（搜英雄），所以不设 WindowDoesNotAcceptFocus
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.engine = engine
        self.corner = corner
        self.expanded = False
        self.target_hwnd = 0      # 游戏窗口（进游戏后）或客户端窗口，点完浮窗把焦点还给它
        self._typing_on = False   # 1.1.9：点进了搜索框、详情窗口真拿到了前台；选好、Esc、收起、玩家点回别处时结束
        self._typing_from = 0     # 1.2.0：点进搜索框之前在前台的窗口（从游戏点进来的才按游戏在前台画）
        self._away_since = None   # 展开后鼠标离开浮窗的时刻
        self._hovered = False     # 这次展开后鼠标是否进过浮窗
        self._auto_opened = False
        self._auto_opened_for = None
        self._missing_hero_notified = False
        self._hold_for_hero = False  # 进游戏没认出英雄自动展开的：选好英雄或玩家手动收起前不自动收
        self._offer_seen = False       # 这局出现过海克斯选择
        self._ingame_since = None      # 这局进对局的时刻：从这时起按钮固定显示
        self._unpin_at = None          # 第一次选择结束后，到这个时刻隐藏按钮
        self._pin_over = False         # 这局按钮固定显示已结束
        self._reveal_until = 0.0
        self._reveal_target = None
        self._names = {}
        self._drag_press_global: QPoint | None = None
        self._drag_win_origin: QPoint | None = None
        self._dragging = False
        self._suppress_next_click = False
        self._last_target_rect = None
        self._last_in_client = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        from .mainwindow import app_icon
        self.btn = QPushButton()
        self.btn.setIcon(app_icon())
        self.btn.setIconSize(QSize(30, 30))
        self.btn.setToolTip("好哥们布隆：点击展开/收起，按住拖动可自由移动位置")
        self.btn.setFixedSize(40, 40)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setStyleSheet(self.BTN_STYLE % 20)
        self.btn.clicked.connect(self._click_toggle)
        self.btn.installEventFilter(self)

        # 详情：单独的窗口（属于图标窗口，跟着它一起关），贴在图标下面
        self.body_win = QWidget(self, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.body_win.setAttribute(Qt.WA_TranslucentBackground)
        self.body_win.setAttribute(Qt.WA_ShowWithoutActivating)
        bw_lay = QVBoxLayout(self.body_win)
        bw_lay.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setObjectName("body")
        self.body.setAttribute(Qt.WA_StyledBackground)
        self.bg_level = "standard"
        self._opacity_pct = max(25, min(100, int(getattr(engine.settings, "overlay_opacity", 85) or 85)))
        self._apply_body_style()
        self.body.setFixedWidth(360)
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(4, 4, 4, 4)
        bl.setSpacing(6)
        # 英雄：高清头像 + 识别结果 / 候选 / 搜索手动选（内嵌清晰深色卡片底，透明模式下也清晰可读）
        hero_card = QFrame()
        hero_card.setObjectName("ovCard")
        hc_lay = QHBoxLayout(hero_card)
        hc_lay.setContentsMargins(8, 6, 8, 6)
        hc_lay.setSpacing(8)
        self.hero_avatar = QLabel()
        self.hero_avatar.setFixedSize(36, 36)
        self.hero_avatar.setAlignment(Qt.AlignCenter)
        self.hero_avatar.hide()
        self.hero_label = QLabel()
        self.hero_label.setTextFormat(Qt.RichText)
        self.hero_label.setWordWrap(True)
        hc_lay.addWidget(self.hero_avatar, 0, Qt.AlignVCenter)
        hc_lay.addWidget(self.hero_label, 1, Qt.AlignVCenter)
        self.cands = QHBoxLayout()
        self.cands.setSpacing(4)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜英雄手动选择：提莫 / 提百万 / tm")
        self._completer_ready = False
        self.search.returnPressed.connect(self._search_pick)
        self.search.installEventFilter(self)
        self.body_win.installEventFilter(self)  # 打字中途详情失去前台
        self.confirm_hero = QPushButton("确认")
        self.confirm_hero.clicked.connect(self._search_pick)
        self.search_box = QWidget()
        search_row = QHBoxLayout(self.search_box)
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(4)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.confirm_hero)
        self.search_feedback = QLabel("未找到英雄，请输入英雄名或从候选项选择")
        self.search_feedback.setWordWrap(True)
        self.search_feedback.setStyleSheet("color:#e7c35a")
        self.search_feedback.hide()
        # 选人/局内队友战绩与一键避坑条（支持本机只读 LCU 胜率、一键标记避坑、记本局胜负）
        self.mate_bar = QFrame()
        self.mate_bar.setObjectName("ovMate")
        ml_wrap = QVBoxLayout(self.mate_bar)
        ml_wrap.setContentsMargins(8, 5, 8, 5)
        ml_wrap.setSpacing(4)
        ml = QHBoxLayout()
        ml.setSpacing(6)
        self.mate_label = QLabel()
        self.mate_label.setTextFormat(Qt.RichText)
        self.mate_label.setWordWrap(True)
        self.btn_copy_mates = QPushButton("复制队友ID")
        self.btn_copy_mates.setProperty("pill", True)
        self.btn_copy_mates.setCursor(Qt.PointingHandCursor)
        self.btn_copy_mates.clicked.connect(self._copy_teammates)
        ml.addWidget(self.mate_label, 1)
        ml.addWidget(self.btn_copy_mates, 0, Qt.AlignVCenter)
        ml_wrap.addLayout(ml)
        self.mate_actions_row = QHBoxLayout()
        self.mate_actions_row.setSpacing(4)
        ml_wrap.addLayout(self.mate_actions_row)
        self._mate_names: list[str] = []
        self._mate_action_sig: tuple = ()
        self.mate_bar.hide()

        # 局内敌方阵容快捷查看与设置区（无需切回桌面 APP，展开可一键选预设或搜英雄补录）
        self.enemy_bar = QFrame()
        self.enemy_bar.setObjectName("ovCard")
        ebl = QVBoxLayout(self.enemy_bar)
        ebl.setContentsMargins(8, 5, 8, 5)
        ebl.setSpacing(5)
        eb_head = QHBoxLayout()
        eb_head.setSpacing(6)
        self.enemy_summary_label = QLabel("<span style='color:#94a3b8'>敌方阵容：按 Tab 自动扫或点右侧设置</span>")
        self.enemy_summary_label.setTextFormat(Qt.RichText)
        self.enemy_summary_label.setWordWrap(True)
        self.btn_global_shield = QPushButton("🛡全局盾")
        self.btn_global_shield.setProperty("pill", True)
        self.btn_global_shield.setCursor(Qt.PointingHandCursor)
        self.btn_global_shield.setToolTip("本局有全局护盾海克斯（如死亡掉蜡烛全队护盾）？点击开启后立刻优先推荐巨蛇之牙破盾")
        self.btn_global_shield.clicked.connect(self._toggle_global_shield)
        self.btn_enemy_toggle = QPushButton("敌方设置 ▾")
        self.btn_enemy_toggle.setProperty("pill", True)
        self.btn_enemy_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_enemy_toggle.clicked.connect(self._toggle_enemy_editor)
        eb_head.addWidget(self.enemy_summary_label, 1)
        eb_head.addWidget(self.btn_global_shield, 0, Qt.AlignVCenter)
        eb_head.addWidget(self.btn_enemy_toggle, 0, Qt.AlignVCenter)
        ebl.addLayout(eb_head)

        self.enemy_editor = QWidget()
        eel = QVBoxLayout(self.enemy_editor)
        eel.setContentsMargins(0, 2, 0, 0)
        eel.setSpacing(5)
        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        for p_label, p_ids in (
            ("多法伤", ("99", "63", "134", "1", "51")),
            ("多物理", ("51", "222", "238", "157", "64")),
            ("多坦克", ("516", "54", "36", "78", "51")),
            ("多回血", ("16", "267", "36", "8", "51")),
        ):
            pb = QPushButton(p_label)
            pb.setCursor(Qt.PointingHandCursor)
            pb.clicked.connect(lambda _=False, ids=list(p_ids): self._apply_enemy_preset(ids))
            preset_row.addWidget(pb)
        btn_clr_e = QPushButton("清空")
        btn_clr_e.setCursor(Qt.PointingHandCursor)
        btn_clr_e.clicked.connect(self._clear_enemies)
        preset_row.addWidget(btn_clr_e)
        eel.addLayout(preset_row)

        e_search_row = QHBoxLayout()
        e_search_row.setSpacing(4)
        self.enemy_search = QLineEdit()
        self.enemy_search.setPlaceholderText("+ 添加敌方英雄（回车）")
        self.enemy_search.returnPressed.connect(self._add_enemy_pick)
        self.enemy_search.installEventFilter(self)
        self._enemy_completer_ready = False
        self._enemy_names: dict[str, str] = {}
        btn_add_e = QPushButton("添加")
        btn_add_e.clicked.connect(self._add_enemy_pick)
        e_search_row.addWidget(self.enemy_search, 1)
        e_search_row.addWidget(btn_add_e)
        eel.addLayout(e_search_row)

        self.enemy_chips_row = QHBoxLayout()
        self.enemy_chips_row.setSpacing(4)
        eel.addLayout(self.enemy_chips_row)
        self._enemy_chip_sig: tuple[str, ...] = ()
        self.enemy_editor.hide()
        ebl.addWidget(self.enemy_editor)

        self.info_card = QFrame()
        self.info_card.setObjectName("ovCard")
        self.info_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        ic_lay = QVBoxLayout(self.info_card)
        ic_lay.setContentsMargins(9, 7, 9, 7)
        ic_lay.setSpacing(6)
        self.info = QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setWordWrap(True)
        self.info.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.info.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.info.setOpenExternalLinks(False)
        self.info.linkActivated.connect(self._link)
        ic_lay.addWidget(self.info)

        # 显式出装操作按钮栏（仅在选定英雄后显示：一键跳过当前推荐件 / 恢复 / 取消本局推荐）
        self.rec_action_bar = QWidget()
        rec_lay = QHBoxLayout(self.rec_action_bar)
        rec_lay.setContentsMargins(0, 2, 0, 0)
        rec_lay.setSpacing(6)
        self._current_skip_id: str = ""
        self.btn_skip_item = QPushButton("⏭ 跳过本件")
        self.btn_skip_item.setCursor(Qt.PointingHandCursor)
        self.btn_skip_item.setStyleSheet(
            "QPushButton{background:#3b2a10;color:#fde68a;border:1px solid #f59e0b;border-radius:6px;padding:3px 8px;font-weight:600}"
            "QPushButton:hover{background:#523a14;border-color:#fbbf24}"
        )
        self.btn_skip_item.clicked.connect(self._click_skip_current)
        self.btn_reset_skip = QPushButton("↺ 恢复")
        self.btn_reset_skip.setCursor(Qt.PointingHandCursor)
        self.btn_reset_skip.clicked.connect(lambda: self._link("reset_skip"))
        self.btn_pause_rec = QPushButton("✕ 取消推荐")
        self.btn_pause_rec.setCursor(Qt.PointingHandCursor)
        self.btn_pause_rec.clicked.connect(lambda: self._link("toggle_pause_rec"))
        rec_lay.addWidget(self.btn_skip_item)
        rec_lay.addWidget(self.btn_reset_skip)
        rec_lay.addStretch(1)
        rec_lay.addWidget(self.btn_pause_rec)
        self.rec_action_bar.hide()
        ic_lay.addWidget(self.rec_action_bar)

        # 本局已选海克斯与最近三选一快捷确认条（仅在识别到三选一或已有已选海克斯时显示，零像素影响初始布局）
        self.aug_pick_bar = QWidget()
        self.aug_pick_lay = QHBoxLayout(self.aug_pick_bar)
        self.aug_pick_lay.setContentsMargins(0, 2, 0, 0)
        self.aug_pick_lay.setSpacing(4)
        self._aug_pick_sig: tuple = ()
        self.aug_pick_bar.hide()
        ic_lay.addWidget(self.aug_pick_bar)

        bl.addWidget(hero_card)
        bl.addLayout(self.cands)
        bl.addWidget(self.search_box)
        bl.addWidget(self.search_feedback)
        bl.addWidget(self.mate_bar)
        bl.addWidget(self.enemy_bar)
        bl.addWidget(self.info_card)
        # 详情的固定面板、常驻浮球与背景开关
        self.pin_panel_btn = QPushButton()
        self.pin_panel_btn.setToolTip("开启后右上角出装/敌方信息面板固定常驻，不再 5 秒自动收起。")
        self.pin_panel_btn.clicked.connect(self._toggle_pin_panel)
        self._pinned_panel = bool(getattr(engine.settings, "overlay_pin_panel", True))
        self._show_pin_panel_btn()
        self.pin_btn = QPushButton()
        self.pin_btn.setToolTip("开启后对局中右上角小圆球一直常驻显示；关闭则移到角落才浮现。")
        self.pin_btn.clicked.connect(self._toggle_pin)
        self._pinned_ball = bool(getattr(engine.settings, "overlay_pin_button", True))
        self._show_pin_btn()
        self.bg_btn = QPushButton()
        self.bg_btn.setToolTip("详情的背景，点一下换：透明 → 半透明 → 不透明。\n"
                               "看不清字就换成不透明，会挡住后面的游戏画面。")
        self.bg_btn.clicked.connect(self._next_bg)
        self._show_bg_btn()
        self.opacity_label = QLabel(f"透明 {self._opacity_pct}%")
        self.opacity_label.setStyleSheet("color:#94a3b8;font-size:11px")
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(25, 100)
        self.opacity_slider.setValue(self._opacity_pct)
        self.opacity_slider.setFixedWidth(58)
        self.opacity_slider.setToolTip("拖动调节悬浮窗卡片透明度（25%–100%）")
        self.opacity_slider.valueChanged.connect(self._on_opacity_slider)
        bg_row = QHBoxLayout()
        bg_row.setSpacing(4)
        bg_row.addWidget(self.pin_panel_btn)
        bg_row.addWidget(self.pin_btn)
        bg_row.addStretch(1)
        bg_row.addWidget(self.opacity_label)
        bg_row.addWidget(self.opacity_slider)
        bg_row.addWidget(self.bg_btn)
        bl.addLayout(bg_row)
        bw_lay.addWidget(self.body)
        lay.addWidget(self.btn)
        self._cand_ids = []

    def showEvent(self, e):
        win.add_companion(int(self.winId()))  # 点浮窗不算离开客户端，标注照常显示
        self._no_activate()
        super().showEvent(e)
        self._publish()

    def _no_activate(self) -> None:
        """1.1.9：点图标、点详情都不抢前台，键盘一直归游戏（游戏丢一次前台再拿回来，可能被 Windows 改成合成显示、锁帧）。
        只有点进搜索框打字时详情窗口才临时能当前台（_start_typing），选好、Esc、收起、点回别处时改回。
        云控 features.panel_no_activate=false 退回 1.1.8：点了浮窗就变前台，点完再还给游戏。"""
        on = cloud.feature("panel_no_activate")
        win.set_no_activate(int(self.winId()), on)
        win.set_no_activate(int(self.body_win.winId()), on and not self._typing_on)

    def owns_foreground(self) -> bool:
        """前台是不是图标、详情或搜索框的补全列表（玩家点进搜索框在打字）。"""
        return self.isVisible() and win.foreground_window() in self._panel_hwnds()

    def typing_source(self) -> int | None:
        """玩家点进搜索框、现在还在详情或补全列表里打字时，点进来之前在前台的窗口；没在打字、不知道从哪来返回 None。"""
        return (self._typing_from or None) if self._typing_on and self.owns_foreground() else None

    def _panel_hwnds(self) -> set[int]:
        """图标、详情和搜索框的补全列表。"""
        out = {int(self.winId()), int(self.body_win.winId())}
        c = self.search.completer()
        if c is not None and c.popup().isVisible():
            out.add(int(c.popup().winId()))
        return out

    def _sync_no_activate(self) -> None:
        """每轮摆放、详情失去前台时：打字中途玩家点回游戏或别处，只把样式改回去，不抢前台；
        云控开关改了，已经显示的浮窗也在下一次点击前跟着改。"""
        if self._typing_on and win.foreground_window() not in self._panel_hwnds():
            self._typing_on = False
            log.debug("浮窗：打字中途前台换走了，详情改回不抢前台")
        self._no_activate()

    def _start_typing(self) -> None:
        hb = int(self.body_win.winId())
        prev = win.foreground_window()
        if prev not in self._panel_hwnds():
            self._typing_from = prev
        elif not self._typing_on:  # 点之前详情已在前台（云控 panel_no_activate=false 时点了就变前台）：不知道从哪来
            self._typing_from = 0
        # 打字中途又点了一下搜索框：留着最初的
        self._typing_on = True
        if win.set_no_activate(hb, False):
            # 刚点了本进程的窗口，Windows 允许换前台；不看 isActiveWindow：点过之后 Qt 就当它是活动窗口了，其实前台还是游戏
            win.give_focus(hb)
        if win.foreground_window() != hb:
            self._typing_on = False  # 没换成（Windows 拒绝）：改回去，免得之后点详情别处又抢前台
            self._no_activate()
        self.search.setFocus()

    def hideEvent(self, e):
        self._typing_on = False
        self.body_win.hide()
        win.set_drawn("ControlPanel", [])
        super().hideEvent(e)

    def moveEvent(self, e):
        super().moveEvent(e)
        self._publish()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._publish()

    def _publish(self) -> None:
        """图标和展开的详情登记成「自己画的」，识别截图时涂掉（详情里有英雄名、海克斯名）。"""
        if not self.isVisible():
            return
        k = self.devicePixelRatioF() or 1.0
        rects = []
        for w in [self] + ([self.body_win] if self.body_win.isVisible() else []):
            r = win.window_rect(int(w.winId())) if win.IS_WINDOWS else None
            if r is None:
                g = w.geometry()
                r = win.Rect(round(g.x() * k), round(g.y() * k), round(g.width() * k), round(g.height() * k))
            rects.append(win.Rect(r.left - 2, r.top - 2, r.width + 4, r.height + 4))
        win.set_drawn("ControlPanel", rects)

    def _place_body(self) -> None:
        """详情窗口贴在图标下面：浮窗在右上角时右边和图标对齐，在左上角时左边对齐。"""
        bw = self.body_win
        if not self.expanded or not self.isVisible():
            if bw.isVisible():
                bw.hide()
                self._typing_on = False
                self._no_activate()
                self._publish()
            return
        bw.adjustSize()
        k = max(1.0, float(self.devicePixelRatioF() or 1.0))
        icon = win.window_rect(int(self.winId())) if win.IS_WINDOWS else None
        if icon:
            hb = int(bw.winId())
            target_phys_w = getattr(self, "_target_phys_w", None)
            if not getattr(self, "_last_in_client", False) and target_phys_w:
                w = int(target_phys_w)
            else:
                w = round(bw.width() * k)
            h = round(bw.height() * k)
            rect_ref = self._last_target_rect
            align_right = (
                (icon.left + icon.width // 2 >= rect_ref.left + rect_ref.width // 2)
                if rect_ref is not None
                else (self.corner == "top-right")
            )
            custom = getattr(getattr(self.engine, "settings", None), "overlay_custom_pos", None)
            has_custom = isinstance(custom, (list, tuple)) and len(custom) == 2
            if not getattr(self, "_last_in_client", False) and rect_ref is not None and align_right and not has_custom:
                # 对局内且未手拖时，右边缘严格对齐右下角小地图右外框（仅 2–5px 物理边距），左右两边与小地图垂直成一直线
                m_px = max(2, round(rect_ref.height * 0.002))
                x = rect_ref.right - m_px - w
            else:
                x = icon.left + icon.width - w if align_right else icon.left
            if rect_ref is not None:
                x = max(rect_ref.left, min(rect_ref.right - w, x))
            target = win.Rect(x, icon.top + icon.height + round(4 * k), w, h)
            if win.window_rect(hb) != target:
                win.set_window_rect(hb, target)  # 还没显示时先摆好再显示，不会在别处闪一下
            if not bw.isVisible():
                win.add_companion(hb)  # 点详情不算离开客户端
                self._no_activate()
                bw.show()
                if win.window_rect(hb) != target:  # Qt 显示时按它记的位置又挪了：摆回来
                    log.debug("浮窗详情：显示后位置 %s，应为 %s", _rect_text(win.window_rect(hb)), _rect_text(target))
                    win.set_window_rect(hb, target)
        else:
            rect_ref = self._last_target_rect
            align_right = (
                (self.x() + self.width() // 2 >= _logical(rect_ref.left + rect_ref.width // 2))
                if rect_ref is not None
                else (self.corner == "top-right")
            )
            x = self.x() + self.width() - bw.width() if align_right else self.x()
            bw.move(x, self.y() + self.height() + 4)
            bw.show()
        self._publish()

    def toggle(self):
        self.expanded = not self.expanded
        self._away_since, self._hovered, self._auto_opened, self._hold_for_hero = None, False, False, False
        if not self.expanded:
            self._pin_panel_opened = True  # 用户手动收起后，本局不再因默认固定自动弹开
        log.debug("浮窗%s", "展开" if self.expanded else "收起")
        self._place_body()

    def _click_toggle(self):
        if getattr(self, "_suppress_next_click", False):
            self._suppress_next_click = False
            return
        self.toggle()
        self.give_back_focus()

    def _save_custom_pos(self) -> None:
        """将当前浮球位置保存为相对游戏窗口的归一化坐标 [rx, ry]，供 place() 持久化复用。"""
        rect = self._last_target_rect
        if rect is None or self._last_in_client:
            return
        k = self.devicePixelRatioF() or 1.0
        cur = win.window_rect(int(self.winId())) if win.IS_WINDOWS else None
        if cur is not None:
            px, py, pw, ph = cur.left, cur.top, cur.width, cur.height
        else:
            px, py = round(self.x() * k), round(self.y() * k)
            pw, ph = round(self.width() * k), round(self.height() * k)
        span_x = max(1, rect.width - pw)
        span_y = max(1, rect.height - ph)
        rx = round(max(0.0, min(1.0, (px - rect.left) / span_x)), 4)
        ry = round(max(0.0, min(1.0, (py - rect.top) / span_y)), 4)
        st = getattr(self.engine, "settings", None)
        if st is not None:
            st.overlay_custom_pos = [rx, ry]
            if hasattr(st, "save"):
                try:
                    st.save()
                except Exception:
                    pass

    def reset_custom_pos(self) -> None:
        """清除自定义拖动位置，恢复到默认右上/左上角。"""
        st = getattr(self.engine, "settings", None)
        if st is not None:
            st.overlay_custom_pos = []
            if hasattr(st, "save"):
                try:
                    st.save()
                except Exception:
                    pass
        if self._last_target_rect is not None:
            self.place(self._last_target_rect, in_client=self._last_in_client)

    def give_back_focus(self):
        # 等这次点击处理完再还焦点，否则 Windows 会在点击结束时又把浮窗激活。
        # 只在前台确实是浮窗（打字中，或云控退回 1.1.8 时点了就激活）时还；前台本来就在游戏、玩家切到了别的程序，什么也不做
        self._typing_on = False
        self._no_activate()
        target = self.target_hwnd

        def back():
            if target and target == self.target_hwnd and win.foreground_window() in self._panel_hwnds():
                win.give_focus(target)
        QTimer.singleShot(0, back)

    def eventFilter(self, obj, ev):
        if obj is self.btn:
            et = ev.type()
            if et == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                gp = ev.globalPosition().toPoint() if hasattr(ev, "globalPosition") else ev.globalPos()
                self._drag_press_global = gp
                self._drag_win_origin = self.pos()
                self._dragging = False
                self._suppress_next_click = False
            elif et == QEvent.MouseMove and self._drag_press_global is not None and (ev.buttons() & Qt.LeftButton):
                gp = ev.globalPosition().toPoint() if hasattr(ev, "globalPosition") else ev.globalPos()
                delta = gp - self._drag_press_global
                if not self._dragging and (abs(delta.x()) >= 5 or abs(delta.y()) >= 5):
                    self._dragging = True
                    self._suppress_next_click = True
                if self._dragging and self._drag_win_origin is not None:
                    nx = self._drag_win_origin.x() + delta.x()
                    ny = self._drag_win_origin.y() + delta.y()
                    rect = self._last_target_rect
                    if rect is not None:
                        lx0, ly0 = _logical(rect.left), _logical(rect.top)
                        lx1 = _logical(rect.right) - self.width()
                        ly1 = _logical(rect.bottom) - self.height()
                        nx = max(lx0, min(lx1, nx))
                        ny = max(ly0, min(ly1, ny))
                    self.move(nx, ny)
                    self._place_body()
                    return True
            elif et == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton:
                was_dragging = self._dragging
                self._drag_press_global = None
                self._drag_win_origin = None
                self._dragging = False
                if was_dragging:
                    self._save_custom_pos()
                    self._publish()
                    self.give_back_focus()
                    return True
        if obj is self.body_win and ev.type() == QEvent.WindowDeactivate and self._typing_on:
            QTimer.singleShot(0, self._sync_no_activate)  # 等 Windows 换完前台再看是不是点到别处了
        if obj in (self.search, getattr(self, "enemy_search", None)) and ev.type() == QEvent.MouseButtonPress:
            self._start_typing()  # 点进搜索框才让详情窗口当前台，不然字打不进来
        if obj in (self.search, getattr(self, "enemy_search", None)) and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            obj.clear()
            self.give_back_focus()
            return True
        return super().eventFilter(obj, ev)

    def _typing(self) -> bool:
        es = getattr(self, "enemy_search", None)
        return self._typing_on and (self.search.hasFocus() or (es is not None and es.hasFocus()))

    def auto_hide(self, phase, in_champ_select: bool = True) -> None:
        """展开后鼠标离开一段时间就收起；若开启了「📌 固定面板」则常驻不收起。"""
        if not self.expanded or not self.isVisible():
            return
        if getattr(self, "_pinned_panel", False) or getattr(self.engine.settings, "overlay_pin_panel", True):
            self._away_since = None
            return
        pos = QCursor.pos()
        if self.frameGeometry().contains(pos) or (self.body_win.isVisible() and self.body_win.frameGeometry().contains(pos)):
            self._hovered, self._away_since = True, None
            return
        # 选英雄阶段自动展开的：一直开着，换英雄时内容跟着换；只有手动点图标收起，进游戏后再按时收起
        # 选英雄阶段秒退回大厅（还是 client 但不在选英雄界面）：照常计时收起，不一直盖在客户端右上角
        # 进游戏没认出英雄自动展开的：一直开着提示手动选，直到选好英雄（update_from 里清掉）或玩家点图标收起。
        # 以前 5 秒就收起，那时多半还在读条，玩家看不到；1.1.2 日志里约 3% 的局整局按全英雄数据推荐
        if self._typing() or (self._auto_opened and phase == "client" and in_champ_select) or self._hold_for_hero:
            self._away_since = None
            return
        now = time.monotonic()
        if self._away_since is None:
            self._away_since = now
        elif now - self._away_since >= AUTO_HIDE_SECONDS:
            log.debug("浮窗：鼠标离开 %d 秒，自动收起（%s）", AUTO_HIDE_SECONDS, phase)
            self.toggle()

    def _ensure_completer(self):
        heroes = self.engine.store.heroes
        if self._completer_ready or not heroes:
            return
        comp, self._names = hero_completer(self.engine.store, self)
        comp.activated.connect(self._completer_pick)
        self.search.setCompleter(comp)
        self._completer_ready = True

    def _completer_pick(self, text):
        hid = self._names.get(text)
        if hid:
            self.engine.set_hero(hid)
            self.search.clear()
            self.search_feedback.hide()
            self.give_back_focus()

    def _search_pick(self):
        t = self.search.text().strip()
        hid = self.engine.store.resolve_hero(self._names.get(t, t)) if t else None
        if not hid:
            self.search_feedback.show()
            return
        self.engine.set_hero(hid)
        self.search.clear()
        self.search_feedback.hide()
        self.give_back_focus()

    def _link(self, href):
        if href == "rescan":
            self.engine.rescan()
            self.give_back_focus()
        elif isinstance(href, str) and href.startswith("route:"):
            parts_r = href.split(":", 2)
            try:
                idx = int(parts_r[1])
            except (IndexError, ValueError):
                idx = 0
            r_items = [x.strip() for x in parts_r[2].split(",") if x.strip()] if len(parts_r) >= 3 else None
            if hasattr(self.engine, "set_build_route"):
                try:
                    self.engine.set_build_route(idx, items=r_items)
                except TypeError:
                    self.engine.set_build_route(idx)
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
            self.give_back_focus()
        elif isinstance(href, str) and href.startswith("skip_item:"):
            iid = href.split(":", 1)[1].strip()
            if hasattr(self.engine, "skip_recommended_item"):
                self.engine.skip_recommended_item(iid or None)
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
            self.give_back_focus()
        elif href == "reset_skip":
            if hasattr(self.engine, "reset_skipped_items"):
                self.engine.reset_skipped_items()
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
            self.give_back_focus()
        elif href == "toggle_pause_rec":
            if hasattr(self.engine, "toggle_shop_recommend_paused"):
                self.engine.toggle_shop_recommend_paused()
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
            self.give_back_focus()
        elif href == "reset_pos":
            self.reset_custom_pos()
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
            self.give_back_focus()
        elif href == "quit":
            from .mainwindow import quit_app
            quit_app(self.engine)

    def _copy_teammates(self) -> None:
        if not self._mate_names:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(self._mate_names))
        self.btn_copy_mates.setText("已复制")
        QTimer.singleShot(1500, lambda: self.btn_copy_mates.setText("复制队友ID"))
        self.give_back_focus()

    def _toggle_avoid_mate(self, raw_name: str, currently_avoid: bool) -> None:
        if hasattr(self.engine, "set_teammate_tag"):
            self.engine.set_teammate_tag(raw_name, None if currently_avoid else "避坑")
            self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _record_outcome(self, won: bool) -> None:
        if hasattr(self.engine, "record_match_outcome"):
            self.engine.record_match_outcome(won)
            self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _toggle_picked_aug(self, aid: str) -> None:
        if hasattr(self.engine, "toggle_picked_augment"):
            self.engine.toggle_picked_augment(aid)
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _sync_aug_pick_bar(self, snap: dict) -> None:
        if not hasattr(self, "aug_pick_bar"):
            return
        picked = [str(x) for x in (snap.get("picked_augments") or ()) if x]
        recent = [str(x) for x in (snap.get("last_offer_slots") or ()) if x]
        # 合并展示：已选海克斯在前 + 最近一组未选卡在后（最多 4 枚芯片，方便 1 键校正）
        ordered = list(dict.fromkeys([*picked, *recent]))[:4]
        sig = (tuple(picked), tuple(ordered))
        if sig == getattr(self, "_aug_pick_sig", ()):
            return
        self._aug_pick_sig = sig
        while self.aug_pick_lay.count():
            item = self.aug_pick_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not ordered:
            self.aug_pick_bar.hide()
            return
        augs_map = getattr(getattr(self.engine, "store", None), "augments", None) or {}
        picked_set = set(picked)
        for aid in ordered:
            name = str((augs_map.get(aid) or {}).get("name") or aid)
            short = name[:5]
            is_on = aid in picked_set
            btn = QPushButton(f"✓{short}" if is_on else f"+{short}")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(f"海克斯「{name}」：{'已启用出装联动，点击取消' if is_on else '点击标记为已选并立刻联动商店出装'}")
            if is_on:
                btn.setStyleSheet(
                    "QPushButton{background:#3b1d5e;color:#e9d5ff;border:1px solid #c084fc;border-radius:5px;padding:1px 6px;font-size:11px;font-weight:600}"
                    "QPushButton:hover{background:#4c1d95}"
                )
            else:
                btn.setStyleSheet(
                    "QPushButton{background:#1e293b;color:#cbd5e1;border:1px solid #475569;border-radius:5px;padding:1px 6px;font-size:11px}"
                    "QPushButton:hover{border-color:#c084fc;color:#f3e8ff}"
                )
            btn.clicked.connect(lambda _=False, x=aid: self._toggle_picked_aug(x))
            self.aug_pick_lay.addWidget(btn)
        self.aug_pick_lay.addStretch(1)
        self.aug_pick_bar.show()

    def _sync_mate_actions(self, mates: list[dict], phase: str | None) -> None:
        sig = (
            phase,
            tuple((str(m.get("raw_name") or ""), str(m.get("tag") or "")) for m in mates[:4]),
        )
        if sig == getattr(self, "_mate_action_sig", ()):
            return
        self._mate_action_sig = sig
        while self.mate_actions_row.count():
            item = self.mate_actions_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for m in mates[:4]:
            rn = str(m.get("raw_name") or "")
            if not rn:
                continue
            short = rn.split("#", 1)[0][:6]
            is_avoid = m.get("tag") == "避坑"
            btn = QPushButton(f"已避坑:{short}" if is_avoid else f"🚫避坑:{short}")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip(f"点击{'取消' if is_avoid else '标记'}「避坑」({rn})，下把再匹配到将在选人界面标红提醒")
            if is_avoid:
                btn.setStyleSheet("QPushButton{background:#7f1d1d;color:#fecaca;border:1px solid #f87171;border-radius:4px;padding:1px 5px;font-size:11px}")
            else:
                btn.setStyleSheet("QPushButton{padding:1px 5px;font-size:11px}")
            btn.clicked.connect(lambda _=False, name=rn, av=is_avoid: self._toggle_avoid_mate(name, av))
            self.mate_actions_row.addWidget(btn)
        if (phase == "ingame" or phase == "postgame") and mates:
            bw = QPushButton("记胜")
            bw.setCursor(Qt.PointingHandCursor)
            bw.setToolTip("记录本局胜利，累计与当前队友的本地同队胜率")
            bw.setStyleSheet("QPushButton{padding:1px 5px;font-size:11px;color:#86efac}")
            bw.clicked.connect(lambda _=False: self._record_outcome(True))
            bl_btn = QPushButton("记负")
            bl_btn.setCursor(Qt.PointingHandCursor)
            bl_btn.setToolTip("记录本局失败，累计与当前队友的本地同队胜率")
            bl_btn.setStyleSheet("QPushButton{padding:1px 5px;font-size:11px;color:#fca5a5}")
            bl_btn.clicked.connect(lambda _=False: self._record_outcome(False))
            self.mate_actions_row.addWidget(bw)
            self.mate_actions_row.addWidget(bl_btn)
        self.mate_actions_row.addStretch(1)

    def _click_skip_current(self) -> None:
        iid = getattr(self, "_current_skip_id", "") or ""
        if iid:
            self._link(f"skip_item:{iid}")

    def _apply_body_style(self) -> None:
        pct = max(25, min(100, int(getattr(self, "_opacity_pct", 85) or 85)))
        card_a = int(round(255 * pct / 100.0))
        border_a = max(35, min(140, int(round(card_a * 0.42))))
        mate_border_a = max(45, min(160, int(round(card_a * 0.52))))
        bg = self.PANEL_BG.get(self.bg_level, self.PANEL_BG["standard"])
        font_px = int(getattr(self, "_ui_font_px", 12) or 12)
        btn_px = max(11, font_px - 1)
        self.body.setStyleSheet(self.STYLE_BODY % (bg, card_a, border_a, card_a, mate_border_a, font_px, font_px, btn_px))

    def _sync_resolution_scale(self, rect, *, in_client: bool = False) -> None:
        """对局中按右下角小地图物理宽度对齐浮窗宽度（默认 100% 即 h×25.5%，首次入局检测到缩放后持久化沿用）；
        选人客户端无小地图，保持 360px 经典宽度以完整展示队友名片。"""
        from ..vision.minimap import DEFAULT_MINIMAP_RATIO, MAX_MINIMAP_RATIO, MIN_MINIMAP_RATIO

        st = getattr(self.engine, "settings", None)
        user_scale = float(getattr(st, "overlay_scale", 1.0) or 1.0)
        user_scale = max(0.8, min(1.25, user_scale))
        h = int(getattr(rect, "height", 0) or 0)
        if h <= 0:
            h = 1080
        # 统一使用主窗（self）的 devicePixelRatioF，避免 body_win 首次显示前返回 1.0 导致 4K 下按 1.5x 二次放大
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0)) if win.IS_WINDOWS else 1.0
        if in_client:
            width_px = max(360, min(460, round(360 * user_scale)))
            self._target_phys_w = None
            base_font, base_icon = 12, 22
        else:
            saved_ratio = float(getattr(st, "minimap_width_ratio", 0.0) or 0.0)
            eff_ratio = saved_ratio if (MIN_MINIMAP_RATIO <= saved_ratio <= MAX_MINIMAP_RATIO) else DEFAULT_MINIMAP_RATIO
            phys_w = max(256, min(round(h * 0.46), round(h * eff_ratio * user_scale)))
            width_px = max(256, min(520, round(phys_w / dpr)))
            self._target_phys_w = phys_w
            if h > 1650 and dpr < 1.25:
                base_font, base_icon = 14, 24
            elif h > 1200 and dpr < 1.25:
                base_font, base_icon = 13, 22
            else:
                base_font, base_icon = 12, 20
        font_px = max(11, min(18, round(base_font * user_scale)))
        icon_px = max(18, min(28, round(base_icon * user_scale)))
        if (
            font_px != getattr(self, "_ui_font_px", 12)
            or width_px != getattr(self, "_ui_width_px", 360)
            or icon_px != getattr(self, "_ui_icon_px", 22)
        ):
            self._ui_font_px = font_px
            self._ui_width_px = width_px
            self._ui_icon_px = icon_px
            self.body.setFixedWidth(width_px)
            self.body_win.setFixedWidth(width_px)
            self._apply_body_style()
            self.body.adjustSize()
            self.body_win.adjustSize()
            if self.expanded and self.isVisible():
                self._place_body()

    def set_opacity_pct(self, pct: int) -> None:
        val = max(25, min(100, int(pct)))
        self._opacity_pct = val
        if hasattr(self, "opacity_label"):
            self.opacity_label.setText(f"透明 {val}%")
        if hasattr(self, "opacity_slider") and self.opacity_slider.value() != val:
            self.opacity_slider.blockSignals(True)
            self.opacity_slider.setValue(val)
            self.opacity_slider.blockSignals(False)
        self._apply_body_style()

    def _on_opacity_slider(self, val: int) -> None:
        self.set_opacity_pct(val)
        st = getattr(self.engine, "settings", None)
        if st is not None:
            st.overlay_opacity = int(self._opacity_pct)
            if hasattr(st, "save"):
                try:
                    st.save()
                except Exception:
                    pass
        self.opacity_changed.emit(self._opacity_pct)

    def set_bg(self, level: str, shown: bool = True) -> None:
        """详情的背景（见 Overlay.apply_bg）。shown：详情里显示「背景」按钮。"""
        self.bg_level = level
        self._apply_body_style()
        self._show_bg_btn()
        self.bg_btn.setVisible(shown)

    def _toggle_global_shield(self) -> None:
        if hasattr(self.engine, "toggle_global_shield_encounter"):
            self.engine.toggle_global_shield_encounter()
            if hasattr(self.engine, "snapshot"):
                self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _toggle_enemy_editor(self) -> None:
        show = not self.enemy_editor.isVisible()
        self.enemy_editor.setVisible(show)
        self.btn_enemy_toggle.setText("收起 ▴" if show else "敌方设置 ▾")
        if show:
            self._ensure_enemy_completer()
        self.body.adjustSize()
        self._place_body()
        self.give_back_focus()

    def _ensure_enemy_completer(self) -> None:
        if getattr(self, "_enemy_completer_ready", False) or not getattr(self.engine.store, "heroes", None):
            return
        comp, self._enemy_names = hero_completer(self.engine.store, self)
        comp.activated.connect(self._add_enemy_text)
        self.enemy_search.setCompleter(comp)
        self._enemy_completer_ready = True

    def _add_enemy_text(self, text: str) -> None:
        hid = self._enemy_names.get(text) or self.engine.store.resolve_hero(text)
        self.enemy_search.clear()
        if hid:
            cur = [h["hero_id"] for h in ((self.engine.snapshot().get("enemies") or {}).get("heroes") or [])]
            if str(hid) not in cur:
                self.engine.set_enemies((cur + [str(hid)])[:5], source="manual")
                self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _add_enemy_pick(self) -> None:
        t = self.enemy_search.text().strip()
        if t:
            self._add_enemy_text(t)

    def _apply_enemy_preset(self, ids: list[str]) -> None:
        self.engine.set_enemies(ids[:5], source="manual")
        self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _remove_enemy_hero(self, hid: str) -> None:
        cur = [h["hero_id"] for h in ((self.engine.snapshot().get("enemies") or {}).get("heroes") or []) if str(h["hero_id"]) != str(hid)]
        self.engine.set_enemies(cur or None, source="manual")
        self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _clear_enemies(self) -> None:
        self.engine.set_enemies(None, source="manual")
        self.update_from(self.engine.snapshot())
        self.give_back_focus()

    def _sync_enemy_bar(self, snap: dict) -> None:
        enemies = snap.get("enemies") or {}
        heroes = enemies.get("heroes") or []
        prof = enemies.get("profile") or {}
        opening = enemies.get("opening_analysis") or {}
        global_shield = bool(snap.get("global_shield_encounter"))
        if hasattr(self, "btn_global_shield"):
            if global_shield:
                self.btn_global_shield.setText("🛡盾:开")
                self.btn_global_shield.setStyleSheet(
                    "QPushButton{background:#78350f;color:#fef3c7;border:1px solid #f59e0b;border-radius:6px;padding:1px 6px;font-weight:600}"
                )
            else:
                self.btn_global_shield.setText("🛡全局盾")
                self.btn_global_shield.setStyleSheet("")
        lines: list[str] = []

        # 仅展示敌方实时阵容、标签与发育优势（去掉已知的我方阵容行，保持浮窗紧凑高信噪比）
        src_map = {"scoreboard_ocr": "Tab实时", "loading_ocr": "加载页", "manual": "手动"}
        src_lbl = src_map.get(str(enemies.get("source") or ""), "")
        if opening.get("live_updated"):
            src_lbl = "Tab实时"
        src_html = f" <span style='color:#64748b'>[{src_lbl}]</span>" if src_lbl else ""
        if heroes:
            names = "/".join(escape(h.get("name") or str(h["hero_id"])) for h in heroes[:5])
            tag_list = list(prof.get("tags") or ())
            if global_shield and "全局护盾" not in tag_list:
                tag_list.insert(0, "全局护盾")
            tags = " ".join(f"<span style='color:#fbbf24'>[{escape(t)}]</span>" for t in tag_list[:3])
            adv = (prof.get("advantage_heroes") or [])
            adv_html = ""
            if adv and adv[0].get("fed"):
                a0 = adv[0]
                kda_p = f"({a0['kda']})" if a0.get("kda") else ""
                adv_html = f" <span style='color:#fca5a5'>⚠优势:{escape(a0['name'])}{escape(kda_p)}</span>"
            lines.append(
                f"<span style='color:#93c5fd'><b>敌方({len(heroes)})</b></span>：{names} {tags}{adv_html}{src_html}".strip()
            )
            if not opening.get("live_updated") and snap.get("phase") == "ingame":
                lines.append("<span style='color:#94a3b8'>提示：按 Tab 可实时刷新敌方装备与发育优势</span>")
        elif global_shield:
            lines.append("<span style='color:#fbbf24'><b>[全局护盾]</b> 已激活破盾优先（物理/战士优先巨蛇之牙）</span>")
        else:
            lines.append("<span style='color:#94a3b8'>敌方阵容：加载页自动识别 / 局中按 Tab 实时刷新敌方装备，或点右侧设置</span>")

        self.enemy_summary_label.setText("<br>".join(lines))
        sig = tuple(str(h["hero_id"]) for h in heroes)
        if sig != getattr(self, "_enemy_chip_sig", ()):
            self._enemy_chip_sig = sig
            while self.enemy_chips_row.count():
                item = self.enemy_chips_row.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            for h in heroes[:5]:
                ehid = str(h["hero_id"])
                btn = QPushButton(f"{h.get('name') or ehid} ×")
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(lambda _=False, cid=ehid: self._remove_enemy_hero(cid))
                self.enemy_chips_row.addWidget(btn)
            if heroes:
                self.enemy_chips_row.addStretch(1)

    def _show_pin_panel_btn(self) -> None:
        on = getattr(self, "_pinned_panel", False)
        self.pin_panel_btn.setText("📌 已固定" if on else "📌 固定")
        self.pin_panel_btn.setProperty("pill", on)
        if self.pin_panel_btn.style():
            self.pin_panel_btn.style().unpolish(self.pin_panel_btn)
            self.pin_panel_btn.style().polish(self.pin_panel_btn)

    def set_pinned_panel(self, on: bool) -> None:
        self._pinned_panel = bool(on)
        self._show_pin_panel_btn()

    def _toggle_pin_panel(self) -> None:
        self._pinned_panel = not getattr(self, "_pinned_panel", False)
        self._show_pin_panel_btn()
        self.pin_panel_toggled.emit(self._pinned_panel)
        self.give_back_focus()

    def _show_pin_btn(self) -> None:
        self.pin_btn.setText("浮球常驻：开" if getattr(self, "_pinned_ball", False) else "浮球常驻：关")

    def set_pinned_ball(self, on: bool) -> None:
        self._pinned_ball = bool(on)
        self._show_pin_btn()

    def _toggle_pin(self) -> None:
        self._pinned_ball = not getattr(self, "_pinned_ball", False)
        self._show_pin_btn()
        self.pin_toggled.emit(self._pinned_ball)
        self.give_back_focus()

    def _show_bg_btn(self) -> None:
        self.bg_btn.setText("背景：" + dict(OVERLAY_BGS).get(self.bg_level, "透明"))

    def _next_bg(self) -> None:
        codes = [code for code, _ in OVERLAY_BGS]
        self.bg_picked.emit(codes[(codes.index(self.bg_level) + 1) % len(codes)] if self.bg_level in codes else codes[0])

    def _set_btn_size(self, d: int) -> None:
        """图标按钮直径（逻辑像素）。"""
        if self.btn.width() != d:
            self.btn.setFixedSize(d, d)
            self.btn.setIconSize(QSize(round(d * 0.75), round(d * 0.75)))
            self.btn.setStyleSheet(self.BTN_STYLE % (d // 2))

    def _game_position(self, rect, width: int, scale: float) -> tuple[int, int]:
        custom = getattr(getattr(self.engine, "settings", None), "overlay_custom_pos", None)
        if isinstance(custom, (list, tuple)) and len(custom) == 2:
            try:
                rx = max(0.0, min(1.0, float(custom[0])))
                ry = max(0.0, min(1.0, float(custom[1])))
                x = rect.left + round(rx * max(0, rect.width - width))
                y = rect.top + round(ry * max(0, rect.height - width))
                x = max(rect.left, min(rect.right - width, x))
                y = max(rect.top, min(rect.bottom - width, y))
                return x, y
            except (TypeError, ValueError):
                pass
        x = rect.right - width - round(12 * scale) if self.corner == "top-right" else rect.left + round(12 * scale)
        return x, rect.top + round(90 * scale)

    def button_needed(self, snap: dict, rect, foreground: bool) -> bool:
        """按需模式下的游戏按钮。只查鼠标位置，不用透明窗口占着热区。

        热区和游戏内按钮使用同一套物理像素坐标，边缘多留 8 个逻辑像素；
        离开后留一点时间供点击。详情或三选一正在显示时不隐藏按钮。
        """
        target = (rect, self.corner)
        if target != self._reveal_target or not foreground:
            self._reveal_target = target
            self._reveal_until = 0.0
        if not foreground:
            return False
        st_s = snap.get("settings") or {}
        if (
            self.expanded
            or (snap.get("offer") and snap.get("evaluation"))
            or self.pinned()
            or st_s.get("overlay_pin_button", getattr(self.engine.settings, "overlay_pin_button", True)) is True
            or st_s.get("overlay_pin_panel", getattr(self.engine.settings, "overlay_pin_panel", True)) is True
            or bool((snap.get("shop") or {}).get("open"))
        ):
            return True
        k = self.devicePixelRatioF() or 1.0
        size, pad = round(GAME_BUTTON * k), round(REVEAL_PAD * k)
        x, y = self._game_position(rect, size, k)
        if win.IS_WINDOWS:
            cx, cy = win.cursor_pos()
        else:
            pos = QCursor.pos()
            cx, cy = round(pos.x() * k), round(pos.y() * k)
        now = time.monotonic()
        if x - pad <= cx < x + size + pad and y - pad <= cy < y + size + pad:
            self._reveal_until = now + BUTTON_REVEAL_SECONDS
        return now < self._reveal_until

    def place(self, rect, in_client: bool = False) -> None:
        """rect：游戏或客户端窗口（物理像素）。在客户端（大厅、选英雄）且浮窗在右上角时，
        图标放在头像右边「在线」那一行、铃铛左边，大小跟着客户端窗口走；进游戏后优先使用用户拖动后的自定义位置，否则贴在默认角落。"""
        self._last_target_rect = rect
        self._last_in_client = in_client
        self._sync_resolution_scale(rect, in_client=in_client)
        if getattr(self, "_dragging", False):
            return
        self._sync_no_activate()
        badge = client_badge(rect) if in_client and rect is not None and self.corner == "top-right" else None
        k = self.devicePixelRatioF() or 1.0
        self._set_btn_size(max(20, round(badge[2] / k)) if badge else GAME_BUTTON)
        self.adjustSize()
        if rect is not None and win.IS_WINDOWS:
            # 和标注层一样按物理像素摆
            hwnd = int(self.winId())
            cur = win.window_rect(hwnd)
            if cur:
                if badge:  # 图标（浮窗最上面靠右）的中心对准算好的位置
                    bw = round(self.btn.width() * k)
                    x, y = badge[0] + bw // 2 - cur.width, badge[1] - bw // 2
                else:
                    x, y = self._game_position(rect, cur.width, k)
                key = (_rect_text(rect), in_client, x, y, cur.width, cur.height)
                if key != getattr(self, "_place_logged", None):
                    self._place_logged = key
                    log.debug("浮窗摆放：%s 窗口 %s，图标 %s，浮窗现在 %s → 摆到 %d,%d（%s，缩放 %g）",
                              "客户端" if in_client else "游戏", _rect_text(rect), badge, _rect_text(cur), x, y,
                              "展开" if self.expanded else "收起", k)
                if (cur.left, cur.top) != (x, y):
                    win.set_window_rect(hwnd, win.Rect(x, y, cur.width, cur.height))
                    self._publish()  # SetWindowPos 不一定触发 Qt 的 moveEvent
                self._place_body()
                return
        if badge:
            bw = self.btn.width()
            self.move(_logical(badge[0]) + bw // 2 - self.width(), _logical(badge[1]) - bw // 2)
            self._place_body()
            return
        if rect is not None:
            if not in_client:
                px, py = self._game_position(rect, round(self.width() * k), k)
                self.move(_logical(px), _logical(py))
                self._place_body()
                return
            left, top, right = _logical(rect.left), _logical(rect.top), _logical(rect.right)
        else:
            g = QGuiApplication.primaryScreen().availableGeometry()
            left, top, right = g.left(), g.top(), g.right()
        x = right - self.width() - 12 if self.corner == "top-right" else left + 12
        self.move(x, top + 90)
        self._place_body()

    def _set_candidates(self, cands):
        ids = [c.get("id") for c in cands]
        if ids == self._cand_ids:
            return
        self._cand_ids = ids
        while self.cands.count():
            w = self.cands.takeAt(0).widget()
            if w:
                w.deleteLater()
        for c in cands[:5]:
            b = QPushButton(c.get("name") or c.get("id"))
            b.clicked.connect(lambda _=False, hid=c.get("id"): (self.engine.set_hero(hid), self.give_back_focus()))
            self.cands.addWidget(b)
        self.cands.addStretch(1)

    def pinned(self) -> bool:
        """对局开始到第一次海克斯选完（再过半秒）：按钮固定显示。"""
        return self._ingame_since is not None and not self._pin_over

    def _first_offer_pin(self, snap: dict) -> None:
        """进对局后按钮固定显示；第一次海克斯选择结束半秒后，按钮连同详情直接隐藏。"""
        if snap.get("phase") != "ingame":
            self._offer_seen, self._ingame_since, self._unpin_at, self._pin_over = False, None, None, False
            return
        now = time.monotonic()
        if self._ingame_since is None:
            self._ingame_since = now
        if self._pin_over:
            return
        if snap.get("offer") and snap.get("evaluation"):
            self._offer_seen = True
            return
        if self._offer_seen and self._unpin_at is None:
            self._unpin_at = now + FIRST_OFFER_HIDE_SECONDS
        if self._unpin_at is not None:
            if now < self._unpin_at:
                return
            why = "第一次海克斯选择结束"
        elif now - self._ingame_since >= PIN_MAX_SECONDS:
            why = f"进对局 {PIN_MAX_SECONDS} 秒还没等到海克斯选择"
        else:
            return
        self._pin_over = True
        # 详情开着也一起收起（按需模式下按钮跟着隐藏）；没认出英雄、正在搜英雄、鼠标在浮窗上时不收
        pos = QCursor.pos()
        on_panel = self.frameGeometry().contains(pos) or (
            self.body_win.isVisible() and self.body_win.frameGeometry().contains(pos))
        if (
            self.expanded
            and not self._hold_for_hero
            and not self._typing()
            and not on_panel
            and not getattr(self, "_pinned_panel", False)
            and not (snap.get("settings") or {}).get("overlay_pin_panel", getattr(self.engine.settings, "overlay_pin_panel", True))
        ):
            self.toggle()
        log.info("%s，游戏按钮不再固定显示", why)

    def update_from(self, snap: dict) -> None:
        # 选英雄阶段识别到新英雄时自动展开一次，方便看胜率、出装、加点
        hid = snap.get("hero_id")
        if snap.get("phase") != "ingame":
            self._missing_hero_notified = False
        elif not hid and not self._missing_hero_notified:
            self._missing_hero_notified = True
            if not self.expanded:
                self.toggle()
            self._hold_for_hero = True  # 本来就开着的也要留住，不然几秒后按时收起
            log.info("未识别到英雄，请手动选择")
        if hid or snap.get("phase") != "ingame":
            self._hold_for_hero = False  # 选好了（手动或补认出）、对局结束：照常按时收起
        if not hid:
            self._auto_opened_for = None  # 英雄清掉了（新的一把）：下一把同一个英雄也再自动展开
        self._first_offer_pin(snap)
        if hid and snap.get("phase") == "client" and self._auto_opened_for != hid:
            self._auto_opened_for = hid
            if not self.expanded:
                log.debug("选英雄：认出英雄 %s，浮窗自动展开", hid)
                self.toggle()
                self._auto_opened = True
        st_s = snap.get("settings") or {}
        pin_panel_on = st_s.get("overlay_pin_panel", getattr(self.engine.settings, "overlay_pin_panel", True)) is True
        if pin_panel_on != getattr(self, "_pinned_panel", False):
            self.set_pinned_panel(pin_panel_on)
        if pin_panel_on and snap.get("phase") == "ingame":
            if self.expanded:
                self._pin_panel_opened = True
            elif not getattr(self, "_pin_panel_opened", False):
                self._pin_panel_opened = True
                self.toggle()
        elif snap.get("phase") != "ingame":
            self._pin_panel_opened = False
        # 赛后回到大厅若有上局队友，自动展开一次浮窗方便玩家直接点「避坑/拉黑」与「记胜/记负」
        post_mates = snap.get("last_match_teammates") or []
        is_postgame = (snap.get("phase") == "client") and (not snap.get("champ_select")) and bool(post_mates)
        if is_postgame:
            pg_sig = tuple(str(m.get("raw_name") or "") for m in post_mates[:4])
            if pg_sig != getattr(self, "_postgame_opened_sig", None):
                self._postgame_opened_sig = pg_sig
                if not self.expanded:
                    self.toggle()
        elif snap.get("phase") == "ingame" or snap.get("champ_select"):
            self._postgame_opened_sig = None
        if not self.expanded:
            return
        self._sync_enemy_bar(snap)
        self._ensure_completer()
        show_win = snap.get("settings", {}).get("show_winrate", True)
        h = snap.get("hero")
        d = self.engine.hero_panel(hid) if hid else None
        if h:
            r = (d or {}).get("rank") or {}
            b = self.engine.hero_brief(hid)
            rating = []
            if b.get("grade"):
                rating.append(f"评级 {b['grade']}")
            if b.get("rank"):
                rating.append(f"胜率第{b['rank']}/{b.get('total') or '?'}")
            if show_win and r.get("win") is not None:
                rating.append(f"胜率 {_pct(r['win'])}")
            if r.get("pick") is not None:
                rating.append(f"出场 {_pct(r['pick'])}")
            head = self._with_hide_hint(h['name'], h['nick'], snap)
            hero_html = head + ("" if head.startswith("<table") else "<br>") + ' · '.join(rating)
        else:
            hero_html = self._with_hide_hint(None, None, snap)
        if self.hero_label.text() != hero_html:
            self.hero_label.setText(hero_html)
        if hasattr(self, "hero_avatar"):
            if h and hid:
                from . import cards as _cards
                pm = _cards.hero_pixmap(getattr(self.engine, "store", None), getattr(self.engine, "icons", None), hid, size=36, radius=8)
                if not pm.isNull():
                    self.hero_avatar.setPixmap(pm)
                    self.hero_avatar.show()
                else:
                    self.hero_avatar.hide()
            else:
                self.hero_avatar.hide()
        self._set_candidates(snap.get("candidates") or [])
        # 局内已识别英雄后隐藏手动输入英雄框，防止打团误触鼠标与抢焦点；未识别到英雄或选人期保留兜底
        if hasattr(self, "search_box"):
            hide_search = (snap.get("phase") == "ingame" and bool(hid))
            if hide_search and not self.search_box.isHidden():
                self.search_box.hide()
                self.search_feedback.hide()
            elif not hide_search and self.search_box.isHidden():
                self.search_box.show()

        parts = []
        self_stats = snap.get("self_stats") or {}
        if self_stats.get("summary_text"):
            self_id = escape(str(self_stats.get("riot_id") or "我"))
            parts.append(f"<span style='color:#7dd3fc'><b>我的战绩({self_id})</b>：{escape(str(self_stats['summary_text']))}</span>")
        cs = snap.get("champ_select")
        mates = (cs or {}).get("teammates") or snap.get("match_teammates") or (post_mates if is_postgame else [])
        mate_names = [m["raw_name"] for m in mates if m.get("raw_name")]
        # 局内隐藏队友栏（无用信息），选人阶段与赛后大厅保留以便一键避坑/拉黑与记胜负
        if mate_names and snap.get("phase") != "ingame":
            from .. import teammate_profile
            self._mate_names = mate_names
            entries: list[str] = []
            for m in mates[:4]:
                rn = m.get("raw_name")
                if not rn:
                    continue
                extra_bits: list[str] = []
                alert = m.get("alert") or teammate_profile.risk_alert(
                    m.get("summary"),
                    local_tag=m.get("tag"),
                    local_note=str(m.get("note") or ""),
                    coop_wins=int(m.get("coop_wins") or 0),
                    coop_losses=int(m.get("coop_losses") or 0),
                )
                if alert:
                    col = "#f87171" if alert.get("level") == "high" else "#fbbf24"
                    extra_bits.append(f"<span style='color:{col}'><b>[{escape(str(alert.get('badge') or '⚠ 偏低'))}]</b></span>")
                elif m.get("tag"):
                    extra_bits.append(f"<span style='color:#4ade80'>[{escape(str(m['tag']))}]</span>")
                stxt = m.get("summary_text") or ""
                if stxt:
                    extra_bits.append(f"<span style='color:#fbbf24'>{escape(stxt)}</span>")
                elif m.get("history_status") == "unavailable" and m.get("source") == "lcu_readonly":
                    extra_bits.append("<span style='color:#94a3b8'>跨区/隐藏战绩</span>")
                cw, cl = int(m.get("coop_wins") or 0), int(m.get("coop_losses") or 0)
                if cw + cl > 0:
                    extra_bits.append(f"<span style='color:#c4b5fd'>(同队{cw}胜{cl}负)</span>")
                elif not stxt and int(m.get("met_count") or 0) >= 2:
                    extra_bits.append(f"<span style='color:#93c5fd'>(同队{int(m['met_count'])}次)</span>")
                entries.append("• " + escape(rn) + (" · " + " ".join(extra_bits) if extra_bits else ""))
            preview = "<br>".join(entries)
            alerts = teammate_profile.team_alerts(mates)
            warn_line = ""
            if alerts:
                a_col = "#f87171" if any(a.get("level") == "high" for a in alerts) else "#fbbf24"
                a_txt = "；".join(f"{escape(a['raw_name'])}({escape(a['reason'])})" for a in alerts[:2])
                warn_head = "🚨 避坑/秒退预警" if any(a.get("dodge_recommended") for a in alerts) else "⚠ 战绩提醒"
                warn_line = f"<br><span style='color:{a_col}'><b>{warn_head}</b>：{a_txt}</span>"
            head_title = f"上局队友({len(mate_names)}) · 可一键避坑/记胜负" if is_postgame else f"队友({len(mate_names)})"
            self.mate_label.setText(f"<span style='color:#93c5fd'><b>{head_title}</b></span><br>{preview}{warn_line}")
            self._sync_mate_actions(mates, "postgame" if is_postgame else snap.get("phase"))
            if not self.mate_bar.isVisible():
                self.mate_bar.show()
        else:
            self._mate_names = []
            self._sync_mate_actions([], snap.get("phase"))
            if not self.mate_bar.isHidden():
                self.mate_bar.hide()
        if cs and (cs.get("bench") or cs.get("cards")):
            parts.append(champ_select_summary(cs, show_win))
        ev = snap.get("evaluation")
        if ev:
            waiting = any((snap.get("offer") or {}).get("pending_columns") or ())
            advice = "卡片更新中，等待识别确认" if waiting else ev['advice']
            parts.append(f"<b>{advice}</b>")
            pk = recommend.pentakill_text(ev.get("pentakill")) if not waiting else ""
            if pk:
                parts.append(f"<span style='color:#c9a0ff'>{escape(pk)}</span>")
        if d:
            hpn = d.get("hero_patch_note") or snap.get("hero_patch_note")
            if isinstance(hpn, dict) and hpn.get("badge"):
                p_dir = str(hpn.get("direction") or "adjust")
                p_col = {"nerf": "#fca5a5", "buff": "#86efac", "new": "#d8b4fe"}.get(p_dir, "#fde047")
                p_ico = {"nerf": "⚠", "buff": "▲", "new": "✦"}.get(p_dir, "◆")
                p_lag = "（胜率数据同步有延迟）" if hpn.get("stats_lag") else ""
                p_short = escape(str(hpn.get("short") or "海克斯大乱斗平衡修正"))
                parts.append(
                    f"<span style='color:{p_col}'><b>{p_ico} {escape(str(hpn['badge']))}海斗修正</b>："
                    f"{p_short}{escape(p_lag)}</span>"
                )
            active_route = int(snap.get("build_route_index") or 0)
            in_game = snap.get("phase") == "ingame"
            icon_sz = int(getattr(self, "_ui_icon_px", 22) or 22)
            parts.extend(
                buildview.lines(
                    d,
                    self.engine.icons,
                    show_win,
                    size=icon_sz,
                    compact=True,
                    active_route=active_route,
                    clickable_routes=True,
                    show_summoners=not in_game,
                )
            )
            sk = buildview.skills_line(d, show_win)
            if sk:
                parts.append(sk)
            inv_confirmed = (snap.get("inventory") or {}).get("confirmed")
            owned_live = list(inv_confirmed) if inv_confirmed else list((snap.get("shop") or {}).get("owned_items") or ())
            rec = self.engine.shop_recommendations(hid, owned_items=owned_live) if hasattr(self.engine, "shop_recommendations") else None
            paused_rec = bool(snap.get("shop_recommend_paused"))
            nxt_id = str((rec or {}).get("next_recommended_id") or "")
            skipped_list = list((rec or {}).get("skipped_items") or ())
            nxt_name = ""
            if paused_rec:
                parts.append("<span style='color:#94a3b8'><b>已取消本局出装框选</b>（点下方按钮可随时恢复）</span>")
            elif rec:
                aug_syns = rec.get("augment_synergies") or []
                if aug_syns:
                    s0 = aug_syns[0]
                    s_name = escape(str(s0.get("name") or s0.get("item_id") or ""))
                    s_reason = escape(str(s0.get("rule_reason") or "已选海克斯高联动"))
                    parts.append(f"<span style='color:#c084fc'><b>海克斯联动（规则·非统计）</b>：{s_reason} → <b>{s_name}</b></span>")
                st_lbl = rec.get("stage_label") or ""
                nxt_comps = rec.get("next_components") or []
                if nxt_comps:
                    c_txt = " + ".join(f"{escape(c.get('name') or '')}({c['price']}g)" if c.get("price") else escape(c.get("name") or "") for c in nxt_comps[:3])
                    nxt_name = str(nxt_comps[0].get("builds_into_name") or "")
                    prefix = f"{escape(st_lbl)} · " if st_lbl else ""
                    parts.append(f"<span style='color:#38bdf8'><b>{prefix}合成件</b>：{c_txt} → {escape(nxt_name)}</span>")
                elif nxt_id:
                    nxt_row = next((x for x in (rec.get("items") or ()) if str(x.get("item_id")) == nxt_id), None)
                    nxt_name = str((nxt_row or {}).get("name") or nxt_id)
                    prefix = f"{escape(st_lbl)} · " if st_lbl else ""
                    parts.append(f"<span style='color:#38bdf8'><b>{prefix}下一件</b>：{escape(nxt_name)}</span>")
            # 更新独立、醒目的「跳过本件 / 恢复 / 取消本局推荐」按钮栏
            if hasattr(self, "rec_action_bar"):
                self._current_skip_id = nxt_id
                if paused_rec:
                    self.btn_skip_item.hide()
                    self.btn_reset_skip.hide()
                    self.btn_pause_rec.setText("✓ 恢复本局推荐")
                    self.btn_pause_rec.setStyleSheet(
                        "QPushButton{background:#14532d;color:#bbf7d0;border:1px solid #4ade80;border-radius:6px;padding:3px 9px;font-weight:600}"
                        "QPushButton:hover{background:#166534}"
                    )
                else:
                    if nxt_id:
                        short_n = nxt_name[:4] if nxt_name else "本件"
                        self.btn_skip_item.setText(f"⏭ 跳过:{short_n}")
                        self.btn_skip_item.setToolTip(f"不想出「{nxt_name or nxt_id}」？点击立刻跳过并清除其在商店里的框选")
                        self.btn_skip_item.show()
                    else:
                        self.btn_skip_item.hide()
                    if skipped_list:
                        self.btn_reset_skip.setText(f"↺ 恢复({len(skipped_list)})")
                        self.btn_reset_skip.show()
                    else:
                        self.btn_reset_skip.hide()
                    self.btn_pause_rec.setText("✕ 取消推荐")
                    self.btn_pause_rec.setToolTip("本局想完全自由出装？点击立刻关闭所有商店推荐框，随时可恢复")
                    self.btn_pause_rec.setStyleSheet(
                        "QPushButton{background:#451a1a;color:#fecaca;border:1px solid #f87171;border-radius:6px;padding:3px 9px;font-weight:600}"
                        "QPushButton:hover{background:#7f1d1d}"
                    )
                if not self.rec_action_bar.isVisible():
                    self.rec_action_bar.show()
            self._sync_aug_pick_bar(snap)
            rules = (rec or {}).get("rule_adjustments") or d.get("rule_adjustments") or []
            if rules and snap.get("settings", {}).get("enemy_rules", True):
                # 按各自规则分项展示，避免把重伤/魔抗装备错拼在破盾规则理由后面
                rule_tags_cn = {
                    "enemy_shield_heavy": "破盾",
                    "enemy_heal_heavy": "重伤",
                    "enemy_fed_ap": "防法核",
                    "enemy_ap_heavy": "魔抗",
                    "enemy_fed_ad": "防物核",
                    "enemy_ad_heavy": "护甲",
                    "enemy_crit_as": "抗暴",
                    "enemy_tank_heavy": "打肉",
                }
                grouped: list[tuple[str, list[str]]] = []
                g_map: dict[str, list[str]] = {}
                for r in rules[:4]:
                    tag = rule_tags_cn.get(str(r.get("rule_id") or ""), "针对")
                    nm = escape(r.get("name") or str(r.get("item_id") or ""))
                    if tag not in g_map:
                        g_map[tag] = []
                        grouped.append((tag, g_map[tag]))
                    if nm and nm not in g_map[tag]:
                        g_map[tag].append(nm)
                seg_html = " ｜ ".join(f"{tag}→<b>{'/'.join(nms[:2])}</b>" for tag, nms in grouped[:3])
                parts.append(f"<span style='color:#fbbf24'><b>阵容提示（规则·非统计）</b>：{seg_html}</span>")
            stat_advice = snap.get("stat_advice")
            if isinstance(stat_advice, dict):
                cw = stat_advice.get("crit_warning")
                if isinstance(cw, dict) and cw.get("detail"):
                    parts.append(f"<span style='color:#fbbf24'><b>{escape(str(cw.get('short_badge') or '⚠ 暴击溢出'))}</b>：{escape(str(cw['detail']))}</span>")
                if stat_advice.get("summary"):
                    parts.append(f"<span style='color:#67e8f9'><b>750g 属性建议</b>：{escape(str(stat_advice['summary']))}</span>")
        else:
            self._current_skip_id = ""
            if hasattr(self, "rec_action_bar") and not self.rec_action_bar.isHidden():
                self.rec_action_bar.hide()
            if hasattr(self, "aug_pick_bar") and not self.aug_pick_bar.isHidden():
                self.aug_pick_bar.hide()
        if snap.get("vision", {}).get("blank"):
            parts.append("<span style='color:#ff7a6b'>游戏可能是全屏模式，无法识别。请在游戏内设置-窗口模式中选择无边框/窗口。</span>")
        parts.append(f"<span style='color:#8b93a7'>{data_status_html(snap.get('data', {}))}</span>")
        reset_pos_link = (
            "　<a href='reset_pos' style='color:#94a3b8'>复位位置</a>"
            if getattr(getattr(self.engine, "settings", None), "overlay_custom_pos", None)
            else ""
        )
        parts.append("<a href='rescan' style='color:#62a8ff'>重新识别</a>"
                     + reset_pos_link
                     + "　<a href='quit' style='color:#ff7a6b'>退出助手</a>")
        html = "<br>".join(parts)
        if self.info.text() != html:
            self.info.setText(html)
            # 取消固定最小高度锁，改由 Qt 按当前宽度自然贴合内容高度，彻底消除文字变少时的上下大黑边
            self.info.setMinimumHeight(0)
            self.info.adjustSize()
            if hasattr(self, "info_card"):
                self.info_card.adjustSize()
            self.body.adjustSize()
            self.body_win.adjustSize()
            self._place_body()  # 详情高度变化时紧贴内容收缩/展开

    HIDE_HINT = "收起后按钮隐藏，鼠标移过来浮现 ↗"
    HIDE_HINT_LEFT = "收起后按钮隐藏，鼠标移到左上角浮现"

    def _with_hide_hint(self, name: str | None, nick: str | None, snap: dict) -> str:
        """英雄名那一行（name 为 None：没认出英雄）。对局中按需模式（收起后按钮会藏起来）在同一行最右边写一句怎么叫出来；
        已开启「常驻浮球」或「固定面板」时不再显示隐藏提示。"""
        st = snap.get("settings") or {}
        on = (
            snap.get("phase") == "ingame"
            and st.get("overlay_on_demand", False) is True
            and not st.get("overlay_pin_button", getattr(self.engine.settings, "overlay_pin_button", True))
            and not st.get("overlay_pin_panel", getattr(self.engine.settings, "overlay_pin_panel", True))
        )
        if name is None:
            first = "<span style='color:#e7c35a'>未识别到英雄，请手动选择</span>"
        else:
            if on and len(name) + len(nick or "") > 11:
                nick = ""
            first = f"<b style='color:#e7c35a;font-size:14px'>{name}</b> {nick or ''}".rstrip()
        if not on:
            return first
        hint = self.HIDE_HINT if self.corner == "top-right" else self.HIDE_HINT_LEFT
        return ("<table width='100%' cellspacing='0' cellpadding='0'><tr>"
                f"<td style='vertical-align:middle'>{first}</td>"
                f"<td align='right' style='vertical-align:middle;padding-left:6px'>"
                f"<p style='white-space:nowrap;color:#aab3c7;font-size:12px'>{hint}</p></td>"
                "</tr></table>")


class _ShopSignalBridge(QObject):
    """跨线程将引擎的商店开/关事件直推到 Qt 主线程，实现按 P 关店 <2ms 瞬时隐藏。"""

    changed = Signal(bool)


class Overlay:
    def __init__(self, engine):
        self.engine = engine
        win.watch_foreground()
        self.badges = BadgeLayer()
        self.badges.icons = engine.icons
        self.champ = ChampSelectLayer()
        self.shop = ShopLayer()
        self.panel = ControlPanel(engine, engine.settings.overlay_corner)
        self.visible = engine.settings.overlay
        self._bg = None
        self.apply_bg()
        self.hotkey = GameHotkey()
        self.hotkey.activated.connect(self._toggle_details)
        self.hotkey.sync(engine.settings.overlay_hotkey, False)
        self.autoshot = AutoShot(engine)  # 设置里开了自动截图时，三选一和选英雄时自动截整屏
        self.timer = QTimer()
        self.timer.timeout.connect(self._tick)
        self.timer.start(250)
        # 商店开/关事件直推：关店时 <2ms 隐藏 ShopLayer，不再苦等定时轮询
        self._shop_bridge = _ShopSignalBridge()
        self._shop_bridge.changed.connect(self._on_shop_state_changed, Qt.QueuedConnection)
        if hasattr(engine, "add_shop_listener"):
            engine.add_shop_listener(self._shop_bridge.changed.emit)
        # 商店框选快速同步定时器（90ms 兜底）：仅在开店或需对齐窗口位置时运行
        self._shop_timer = QTimer()
        self._shop_timer.timeout.connect(self._tick_shop_fast)
        self._shop_timer.start(90)

    def _on_shop_state_changed(self, is_open: bool) -> None:
        if getattr(self, "shop", None) is None:
            return
        if not is_open:
            self.shop.shop = None
            if self.shop.isVisible():
                self.shop.hide()
            return
        self._tick_shop_fast()

    def _tick_shop_fast(self) -> None:
        if not getattr(self, "visible", True) or getattr(self, "shop", None) is None:
            return
        cur_shop = self.engine.state.get("shop") if hasattr(self.engine, "state") else None
        if not cur_shop:
            if self.shop.shop is not None or self.shop.isVisible():
                self.shop.shop = None
                self.shop.hide()
            return
        snap = self.engine.snapshot()
        game = win.find_game_window()
        grect = win.client_rect(game) if game else None
        over_game = bool(grect and win.is_foreground(game))
        self.shop.update_from(snap, grect if over_game else None, game or 0)

    def set_visible(self, on: bool):
        self.visible = on
        if on:
            self._tick()
        else:
            self.hotkey.sync(self.engine.settings.overlay_hotkey, False)
            self.panel.hide()
            self.badges.hide()
            self.champ.hide()
            if getattr(self, "shop", None) is not None:
                self.shop.hide()

    def apply_bg(self) -> None:
        """详情的背景（详情里的「背景」按钮，1.2.0）：透明（1.1.9 的样子）/ 半透明 / 不透明。
        只改右上角详情面板，三选一标签、选英雄标注不变。云控 features.overlay_bg=false 退回 1.1.9：
        按透明画、详情里不显示按钮，玩家选的留着。"""
        on = cloud.feature("overlay_bg")
        level = self.engine.settings.overlay_bg if on else "standard"
        if (level, on) == self._bg:
            return
        self._bg = (level, on)
        log.info("详情背景 %s（云控开关 overlay_bg=%s）", level, "开" if on else "关")
        self.panel.set_bg(level, shown=on)

    def _toggle_details(self) -> None:
        """处理按键时重新核对前台，丢弃切出游戏前排队的消息。"""
        if not self.visible:
            return
        snap = self.engine.snapshot()
        game = win.find_game_window()
        target = game or win.find_client_window()
        playing = snap.get("phase") == "ingame" if game else (
            snap.get("phase") == "client" and bool(snap.get("champ_select")))
        if (not playing or not target or not win.client_rect(target) or not win.is_foreground(target)
                or self._panel_typing() or not cloud.feature("overlay_hotkey", False)):
            self.hotkey.sync(self.engine.settings.overlay_hotkey, False)
            return
        self.panel.toggle()
        self._tick()  # 按需模式下按钮可能完全隐藏：展开后立即摆放并显示详情。

    def _panel_typing(self) -> bool:
        """1.2.0：前台是详情或补全列表（玩家在搜英雄）。这时快捷键不注册、排队的按键也不处理，免得打字时收起详情。
        云控 features.panel_typing_in_game=false 退回 1.1.9（前台是详情也按游戏在前台算）。"""
        return cloud.feature("panel_typing_in_game") and self.panel.owns_foreground()

    def _tick(self):
        crashlog.enforce_limit()
        if not getattr(self, "visible", True):
            self.hotkey.sync(self.engine.settings.overlay_hotkey, False)
            return
        snap = self.engine.snapshot()
        if snap.get("vision", {}).get("blank") and not getattr(self, "_blank_warned", False):
            self._blank_warned = True  # 每次打开软件最多提醒一次
            notify = getattr(self, "notify", None)
            if notify:
                notify("游戏可能是全屏模式，无法识别。请在游戏内设置-窗口模式中选择无边框/窗口。")
        game = win.find_game_window()
        grect = win.client_rect(game) if game else None
        game_foreground = bool(grect and win.is_foreground(game))
        # 1.2.0：从游戏点进详情搜英雄时前台是详情窗口（或补全列表），游戏还在后面，按游戏在前台画、不藏浮窗。
        # 1.1.9 可能当成离开了游戏，按需模式把浮窗藏掉，输入框焦点跟着丢，没认出英雄时手动选不了。
        # 从盖在游戏上的别的程序点进来的不算，标签照旧不画到那个程序上。打字期间只看点进来之前是谁在前台，
        # 不再看 is_foreground：前台监听没装上时它记的可能还是游戏；不知道从哪来（点之前详情已在前台）才照旧看它。
        # 云控 features.panel_typing_in_game=false 退回 1.1.9
        source = self.panel.typing_source() if cloud.feature("panel_typing_in_game") else None
        over_game = game_foreground if source is None else bool(grect) and source == game
        self.badges.update_from(snap, grect if over_game else None, game)
        if getattr(self, "shop", None) is not None:
            self.shop.update_from(snap, grect if over_game else None, game)
        client = None if grect else win.find_client_window()
        crect = win.client_rect(client) if client else None
        # 1.2.0 起不注册详情快捷键（不好按，只用鼠标唤出）；云控 features.overlay_hotkey=true 退回 1.1.9
        typing = self._panel_typing()
        hotkey_active = cloud.feature("overlay_hotkey", False) and not typing and (
            (snap.get("phase") == "ingame" and game_foreground) or (
                snap.get("phase") == "client" and bool(snap.get("champ_select"))
                and bool(crect and win.is_foreground(client))))
        self.hotkey.sync(self.engine.settings.overlay_hotkey, bool(hotkey_active))
        # 标注层置顶：客户端不在前台（切到别的窗口）时隐藏，免得盖在别的程序上
        self.champ.update_from(snap, crect if crect and win.is_foreground(client) else None, client or 0)
        self.autoshot.tick(snap, grect, crect if crect and win.is_foreground(client) else None)
        self.panel.target_hwnd = game or client or 0
        self.panel.update_from(snap)
        self.panel.auto_hide(snap.get("phase"), bool(snap.get("champ_select")))
        # 选英雄阶段跟随客户端窗口，进游戏后跟随游戏窗口；两者都不在时不显示浮窗（用托盘和主界面）
        rect = grect or crect
        if rect is None:
            if self.panel.isVisible():
                log.debug("浮窗：游戏和客户端窗口都找不到，隐藏")
            self.panel.hide()
            return
        on_demand = snap.get("settings", {}).get("overlay_on_demand", False) is True
        if on_demand and grect and snap.get("phase") == "ingame":
            if not self.panel.isVisible():
                # 隐藏时也跟随目标显示器，让 Qt 收到 DPI 变化；不先 show，免得每轮闪一下。
                self.panel.place(grect)
            if not self.panel.button_needed(snap, grect, over_game):
                if self.panel.isVisible():
                    if self.panel.expanded:  # 开着的详情被藏掉：记下当时谁在前台，好查焦点问题
                        log.info("浮窗：游戏不在前台，藏起开着的详情（前台 %s）", win.describe(win.foreground_window()))
                    self.panel.hide()
                return
        if not self.panel.isVisible():
            log.debug("浮窗：显示（%s）", "游戏" if grect else "客户端")
            self.panel.show()
        self.panel.place(rect, in_client=grect is None)


SINGLE_INSTANCE = "haidoubangshou-single-instance"


def version_notice(settings) -> str | None:
    """刚更新过（这次的版本和上次运行的不一样）就返回一句提示；第一次安装不提示。记下这次的版本。
    老版本没记过 last_version：有设置文件就算更新过来的。"""
    from .. import __version__
    last = settings.last_version
    if last == __version__:
        return None
    settings.last_version = __version__
    settings.save()
    return f"已更新到 {__version__}" if last or not getattr(settings, "fresh_install", True) else None


def run(make_engine, minimized: bool = False) -> int:
    """启动图形界面。已有实例在运行时，只通知它显示主窗口然后退出。"""
    import getpass
    import sys

    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    from . import theme
    from .mainwindow import MainWindow, Tray, app_icon

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("好哥们布隆")
    app.setWindowIcon(app_icon())
    theme.apply(app)

    name = f"{SINGLE_INSTANCE}-{getpass.getuser()}"

    def notify_running() -> bool:
        for _ in range(3):  # 已有的助手可能正忙，多试几次
            probe = QLocalSocket()
            probe.connectToServer(name)
            if probe.waitForConnected(1000):
                probe.write(b"show")
                probe.flush()
                probe.waitForBytesWritten(1000)
                return True
        return False

    if not single_instance.acquire(name):
        # 已经有助手在跑：让它显示主窗口。通知不到时多半是旧进程正在退出（例如更新后自动重启），
        # 等它退出后接班；等不到就不再起第二个
        if notify_running():
            return 0
        if single_instance.denied:  # 通知不到以管理员身份运行的那个：告诉玩家它在哪，不再起第二个
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(None, "好哥们布隆",
                                    "好哥们布隆已经在运行（是以管理员身份打开的），请在屏幕右下角托盘里找它。\n"
                                    "想换成普通方式打开，先在托盘图标上右键退出它。")
            return 0
        if not single_instance.acquire(name, 10_000):
            return 0
    QLocalServer.removeServer(name)
    server = QLocalServer()
    server.listen(name)
    from ..config import app_home
    if cloud.feature("crash_log"):  # 确认是唯一实例后再开：第二个实例不能清掉正在用的记录
        crashlog.enable(app_home())

    engine = make_engine()
    theme.apply(app, getattr(engine.settings, "theme_mode", "system"))
    engine.start()
    ov = Overlay(engine)
    ov.set_visible(engine.settings.overlay)
    main_win = MainWindow(engine, ov)
    tray = Tray(engine, main_win, ov)
    main_win.tray = tray
    tray.show()

    def on_second_instance():
        conn = server.nextPendingConnection()
        if conn:
            conn.readAll()
            conn.disconnectFromServer()
            conn.deleteLater()  # 父对象是 server：不删的话每次双击图标留一个连接
        main_win.show_and_raise()
        main_win.check_update()  # 用户再点一次图标：顺便查更新，不用退出重开

    server.newConnection.connect(on_second_instance)
    note = version_notice(engine.settings)
    if note:
        tray.showMessage("好哥们布隆", note, app_icon(), 8000)
    ov.notify = lambda text: tray.showMessage("好哥们布隆", text, app_icon(), 12000)
    if not engine.settings.seen_welcome:
        def welcome():
            main_win.start_onboarding_tour(defer_if_busy=True)
        QTimer.singleShot(1200, welcome)
    failed = patch.take_failure()
    if failed:
        incomplete = patch.rollback_incomplete()
        log.warning("上次更新没装上%s：%s", "，旧文件没有全部还原" if incomplete else "", failed)
        tray.showMessage("好哥们布隆",
                         "上次更新没有装上，也没能完全恢复原版本。请到官网重新下载安装。" if incomplete
                         else "上次更新没有装上，已恢复原版本。打开主界面点「立即更新」再试一次。",
                         app_icon(), 10000)
    main_win.check_update()
    main_win.refresh_rank_if_stale()
    if not minimized:
        main_win.show_and_raise()
    app._keep = (ov, main_win, tray, server)  # 保持引用
    return app.exec()
