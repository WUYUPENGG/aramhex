"""首次安装 6 步交互式使用教程（联动主窗口自动切页并高亮对应导航项）。

- 首次安装打开主界面时自动弹出，替代旧版单句无边框弹窗；
- 每点击「下一步」自动切换主窗口到对应功能页面并高亮目标入口，清楚说明依次点哪里、每一块做什么；
- 支持「上一步 / 下一步 / 跳过引导」，随时可从主界面顶部「使用教程」按钮重新打开；
- 对局中自动推迟弹出，绝不抢占游戏前台焦点。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


@dataclass(frozen=True)
class TourStep:
    key: str
    title: str
    where: str
    body_html: str
    tab_index: int | None = None
    highlight_nav: int | None = None
    highlight_attr: str | None = None


TOUR_STEPS: tuple[TourStep, ...] = (
    TourStep(
        key="window_mode",
        title="欢迎使用好哥们布隆 · 第一步先确认窗口模式",
        where="《英雄联盟》游戏内设置 → 视频 → 窗口模式",
        body_html=(
            "开始前请务必将游戏设为 <b>无边框</b> 或 <b>窗口</b> 模式："
            "<br><br>"
            "· <b>无边框 / 窗口模式</b>：助手可正常截屏识别英雄、海克斯三选一与商店装备，并叠加透明框选；<br>"
            "· <b>全屏模式</b>：系统无法截取游戏画面，浮窗也无法盖在游戏上方；<br>"
            "· 助手坚持 <b>纯只读 / 截屏显示</b> 原则，不做抢英雄、自动接受或内存读取。"
        ),
        tab_index=None,
        highlight_nav=None,
    ),
    TourStep(
        key="builds",
        title="出装与加点：自动识别英雄 + 核心路线 + 版本修正",
        where="点击左侧导航「出装与加点」· 顶部搜索框（Ctrl+K）",
        body_html=(
            "进入选人或对局后，助手会自动识别你的英雄并在此页展示："
            "<br><br>"
            "· <b>海斗专属版本改动</b>：若该英雄在本版本有海克斯大乱斗平衡修正（增强/削弱），会在顶部醒目提醒；<br>"
            "· <b>核心三件套与加点</b>：支持在右上角切换参考分段（全体 / 前 5%）；<br>"
            "· <b>敌方阵容抗性提示 & 队友名片</b>：可按敌方阵容自动提示重伤/破盾/双抗，并查看本区队友近况；<br>"
            "· 中途启动助手时，点上方 <b>搜索框（Ctrl+K）</b> 可手动秒选英雄。"
        ),
        tab_index=0,
        highlight_nav=0,
        highlight_attr="search",
    ),
    TourStep(
        key="ranking",
        title="英雄排行：挑强力大乱斗英雄，一点直达详情",
        where="点击左侧导航「英雄排行」",
        body_html=(
            "开局摇人或想了解当前版本大乱斗强势英雄时，点左侧 <b>「英雄排行」</b>："
            "<br><br>"
            "· 支持按 <b>定位</b>（战士 / 法师 / 射手 / 辅助 / 坦克 / 刺客）、<b>梯队（S–D）</b> 和 <b>胜率 / 出场率</b> 快速筛选；<br>"
            "· 点击榜单里任意英雄，立即跳转到该英雄的出装与海克斯详情；<br>"
            "· 看完点左上角 <b>「← 返回」</b> 或按 <b>Esc</b> 即可回到榜单原位。"
        ),
        tab_index=3,
        highlight_nav=3,
    ),
    TourStep(
        key="augments",
        title="海克斯选择：三选一实时标注 + 版本削弱/增强提醒",
        where="点击左侧导航「海克斯选择」",
        body_html=(
            "局内弹出海克斯三选一时，游戏画面与本页会同步给出推荐："
            "<br><br>"
            "· <b>三选一实时标注</b>：直接标出「首选 / 可选 / 可考虑刷新」，已重随卡位还会提示改刷其他空位；<br>"
            "· <b>版本改动 & 数据延迟提醒</b>：若某张海克斯在最新公告中被增强、削弱或新增，卡片与下方符文榜都会带彩色角标提醒；<br>"
            "· <b>按阶梯查榜</b>：下方可按「棱彩 / 黄金 / 白银」浏览该英雄高胜率符文；<br>"
            "· 识别错位时，点本页的 <b>「重新识别」</b> 或 <b>「重新校准卡片位置」</b> 即可修复。"
        ),
        tab_index=1,
        highlight_nav=1,
    ),
    TourStep(
        key="ingame_overlay",
        title="对局内自动运行：小地图浮窗 + 商店框选",
        where="进入游戏后自动显示（无需切回桌面）",
        body_html=(
            "进入嚎哭深渊对局后，三大自动化能力会全程陪跑："
            "<br><br>"
            "· <b>右上角小地图对齐浮窗</b>：实时展示当前英雄海斗修正、核心三件、敌方出装威胁、<b>🛡全局盾</b> 一键破盾开关及 <b>跳过本件</b> 按钮；<br>"
            "· <b>按 P 打开商店</b>：自动以 <b>棱彩圣殿</b> 特效框选首件、命运武器/海克斯联动、针对装（重伤/破盾）与合成件，关店毫秒级防残影；<br>"
            "· <b>750g 属性锻造 & 暴击溢出</b>：自动根据当前面板提示最优属性与暴击溢出预警。"
        ),
        tab_index=0,
        highlight_nav=0,
    ),
    TourStep(
        key="settings",
        title="个性化设置：框选皮肤、低配省电与只读开关",
        where="点击左侧导航「设置」· 随时点顶部「使用教程」重看",
        body_html=(
            "最后一步，点左侧 <b>「设置」</b> 可按你的电脑和偏好微调（所有选项修改即保存）："
            "<br><br>"
            "· <b>选取框风格</b>：默认「棱彩圣殿」，还内置海克斯精工 / 极地霜刻 / 战术战徽 / 极简经典共 5 套可选；<br>"
            "· <b>低配省电模式</b>：老旧笔记本或核显机勾选后自动降低扫描频率并切换静态边框，保护团战帧数；<br>"
            "· <b>本机 LCU / 2999 只读开关</b>与<b>开机自启</b>：均可随时一键开关。<br><br>"
            "以后随时可点主界面右上角 <b>「使用教程」</b> 重新查看本向导，祝把把胡棱彩！"
        ),
        tab_index=2,
        highlight_nav=2,
    ),
)


class OnboardingTourDialog(QDialog):
    """联动 MainWindow 的 6 步交互式新手引导卡。"""

    tour_finished = Signal(bool)  # True=正常完成，False=跳过/关闭

    def __init__(self, main_window, steps: tuple[TourStep, ...] = TOUR_STEPS, parent=None):
        super().__init__(parent or main_window)
        self._main = main_window
        self._steps = steps
        self._index = 0
        self._highlighted: list[QWidget] = []
        self._completed = False
        self._emitted = False

        self.setObjectName("onboardingTour")
        self.setWindowTitle("好哥们布隆 · 新手使用教程")
        self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setModal(False)
        self.setMinimumWidth(460)
        self.setMaximumWidth(540)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        # 顶部：步骤计数 + 进度点
        top = QHBoxLayout()
        top.setSpacing(8)
        self.step_chip = QLabel()
        self.step_chip.setTextFormat(Qt.RichText)
        top.addWidget(self.step_chip)
        top.addStretch(1)
        self.dots_label = QLabel()
        self.dots_label.setTextFormat(Qt.RichText)
        top.addWidget(self.dots_label)
        root.addLayout(top)

        # 标题
        self.title_label = QLabel()
        self.title_label.setTextFormat(Qt.RichText)
        self.title_label.setWordWrap(True)
        root.addWidget(self.title_label)

        # 点击位置指引卡
        self.where_box = QFrame()
        self.where_box.setObjectName("tourWhere")
        wl = QHBoxLayout(self.where_box)
        wl.setContentsMargins(10, 7, 10, 7)
        self.where_label = QLabel()
        self.where_label.setTextFormat(Qt.RichText)
        self.where_label.setWordWrap(True)
        wl.addWidget(self.where_label, 1)
        root.addWidget(self.where_box)

        # 正文说明
        self.body_label = QLabel()
        self.body_label.setTextFormat(Qt.RichText)
        self.body_label.setWordWrap(True)
        root.addWidget(self.body_label)

        root.addStretch(1)

        # 底部操作条
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_skip = theme.mark(QPushButton("跳过引导"), ghost=True)
        self.btn_skip.setCursor(Qt.PointingHandCursor)
        self.btn_skip.clicked.connect(self._on_skip)
        self.btn_prev = QPushButton("上一步")
        self.btn_prev.setCursor(Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self.prev_step)
        self.btn_next = theme.mark(QPushButton("下一步"), primary=True)
        self.btn_next.setCursor(Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self.next_step)
        foot.addWidget(self.btn_skip)
        foot.addStretch(1)
        foot.addWidget(self.btn_prev)
        foot.addWidget(self.btn_next)
        root.addLayout(foot)

        self._apply_step(0)

    @property
    def current_step(self) -> int:
        return self._index

    def _clear_highlights(self) -> None:
        for w in self._highlighted:
            try:
                w.setProperty("tourHighlight", False)
                if w.style():
                    w.style().unpolish(w)
                    w.style().polish(w)
            except RuntimeError:
                pass
        self._highlighted.clear()

    def _highlight_widget(self, widget: QWidget | None) -> None:
        if widget is None:
            return
        try:
            widget.setProperty("tourHighlight", True)
            if widget.style():
                widget.style().unpolish(widget)
                widget.style().polish(widget)
            self._highlighted.append(widget)
        except RuntimeError:
            pass

    def _apply_step(self, idx: int) -> None:
        self._index = max(0, min(len(self._steps) - 1, idx))
        step = self._steps[self._index]
        total = len(self._steps)

        self._clear_highlights()
        if self._main is not None:
            if step.tab_index is not None and hasattr(self._main, "tabs"):
                if 0 <= step.tab_index < self._main.tabs.count():
                    self._main.tabs.setCurrentIndex(step.tab_index)
            if step.highlight_nav is not None and hasattr(self._main, "_nav_buttons"):
                navs = self._main._nav_buttons
                if 0 <= step.highlight_nav < len(navs):
                    self._highlight_widget(navs[step.highlight_nav])
            if step.highlight_attr and hasattr(self._main, step.highlight_attr):
                self._highlight_widget(getattr(self._main, step.highlight_attr))

        self.step_chip.setText(
            f"<span style='color:{theme.ACCENT};font-weight:700;font-size:12px'>"
            f"新手教程 · 第 {self._index + 1} / {total} 步</span>"
        )
        dots = []
        for i in range(total):
            col = theme.ACCENT if i == self._index else (theme.GOOD if i < self._index else theme.MUTED)
            sym = "●" if i <= self._index else "○"
            dots.append(f"<span style='color:{col};font-size:11px'>{sym}</span>")
        self.dots_label.setText(" ".join(dots))

        self.title_label.setText(f"<span style='font-size:16px;font-weight:700;color:{theme.TEXT}'>{step.title}</span>")
        self.where_box.setStyleSheet(
            f"QFrame#tourWhere{{background:{theme.ACCENT_BG};border:1px solid {theme.LINE};border-radius:8px;}}"
        )
        self.where_label.setText(
            f"<span style='color:{theme.ACCENT};font-weight:600;font-size:12.5px'>👉 点击位置：{step.where}</span>"
        )
        self.body_label.setText(
            f"<div style='color:{theme.TEXT_2};font-size:13px;line-height:1.65'>{step.body_html}</div>"
        )

        self.btn_prev.setEnabled(self._index > 0)
        is_last = self._index == total - 1
        self.btn_next.setText("完成并开始使用" if is_last else "下一步 →")
        self.adjustSize()

    def position_beside_main(self) -> None:
        """默认停靠在主窗口右下区域，避免遮挡左侧导航高亮按钮。"""
        if self._main is None:
            return
        geo = self._main.frameGeometry()
        if geo.width() <= 0 or geo.height() <= 0:
            return
        w = max(self.width(), self.sizeHint().width())
        h = max(self.height(), self.sizeHint().height())
        x = geo.right() - w - 24
        y = geo.bottom() - h - 24
        if x < geo.left() + 190:
            x = geo.left() + max(20, (geo.width() - w) // 2)
        if y < geo.top() + 40:
            y = geo.top() + max(40, (geo.height() - h) // 2)
        self.move(x, y)

    def next_step(self) -> None:
        if self._index < len(self._steps) - 1:
            self._apply_step(self._index + 1)
        else:
            self._completed = True
            self.accept()

    def prev_step(self) -> None:
        if self._index > 0:
            self._apply_step(self._index - 1)

    def _on_skip(self) -> None:
        self._completed = False
        self.reject()

    def _finish_cleanup(self) -> None:
        self._clear_highlights()
        if not self._emitted:
            self._emitted = True
            self.tour_finished.emit(self._completed)

    def accept(self) -> None:
        self._finish_cleanup()
        super().accept()

    def reject(self) -> None:
        self._finish_cleanup()
        super().reject()

    def closeEvent(self, e) -> None:
        self._finish_cleanup()
        super().closeEvent(e)
