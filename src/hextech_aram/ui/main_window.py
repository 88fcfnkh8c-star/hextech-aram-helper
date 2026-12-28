"""无边框伴侣窗、内联导航、设置与托盘生命周期。"""

from PySide6.QtCore import QPointF, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QMainWindow, QMenu,
    QMessageBox, QPlainTextEdit, QProgressBar, QSizePolicy, QStackedWidget, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from ..config import APP_VERSION, FROZEN, AppSettings, is_safe_url
from .app_controller import AppController
from .hud_monitor import HudMonitor
from .overlay_window import OverlayWindow
from .region_calibrator import RegionCalibrator
from .theme import (
    AMBER, BAND_NAMES, CYAN, GOLD, MUTED, PHASES, TEXT, TitleBar, apply_theme, brand_icon,
    button, emblem, label, segments, window_shell,
)
from .views.history_view import HistoryView, MatchDialog
from .views.match_view import MatchView
from .views.settings_view import SettingsDialog
from .views.tier_list_view import TierListView

_MINIMUM = QSize(356, 540)
_NARROW, _WIDE = 384, 760


def _symbol(name):
    """在不同 DPI 和字体环境下绘制一致的线性窗口图标。"""
    pixmap = QPixmap(60, 60)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        painter.scale(3, 3)
        painter.translate(10, 10)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#B9CDE3"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if name == "settings":
            painter.drawEllipse(QPointF(), 2.6, 2.6)
            painter.drawEllipse(QPointF(), 6.2, 6.2)
            painter.setPen(QPen(QColor("#B9CDE3"), 2.5))
            for _ in range(8):
                painter.drawLine(0, 6, 0, 8)
                painter.rotate(45)
        elif name == "close":
            painter.drawLine(-5, -5, 5, 5)
            painter.drawLine(-5, 5, 5, -5)
        else:
            x, y = (7, 3) if name == "expand" else (3, 7)
            for _ in range(4):
                painter.drawLine(x, x, y, x)
                painter.drawLine(x, x, x, y)
                painter.rotate(90)
    return QIcon(pixmap)


class _ResizeHandle(QWidget):
    def __init__(self, parent, horizontal, vertical):
        super().__init__(parent)
        self.horizontal, self.vertical = horizontal, vertical
        self.setCursor(Qt.SizeFDiagCursor if horizontal and vertical
                       else Qt.SizeHorCursor if horizontal else Qt.SizeVerCursor)
        self.start = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start = event.globalPosition().toPoint()
            self.original = self.window().size()

    def mouseMoveEvent(self, event):
        if self.start is not None and event.buttons() & Qt.LeftButton:
            delta = event.globalPosition().toPoint() - self.start
            self.window().resize(self.original.width() + (delta.x() if self.horizontal else 0),
                                 self.original.height() + (delta.y() if self.vertical else 0))

    def mouseReleaseEvent(self, event):
        if self.start is not None and self.window().size() != self.original:
            self.window().hud_monitor.redock_after_resize()
        self.start = None


class UpdateBanner(QFrame):
    """显示可收起的更新提示，查看详情、下载与重启均由玩家主动触发。"""

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setObjectName("highlight")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 4, 9, 4)
        layout.setSpacing(2)
        top = QHBoxLayout()
        self.summary = label("", 12, GOLD, True)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.summary, 1)
        self.collapse = button("收起")
        top.addWidget(self.collapse)
        layout.addLayout(top)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.status = label("", 11, CYAN)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.progress = QProgressBar()
        self.progress.setFixedSize(50, 5)
        self.progress.setTextVisible(False)
        row.addWidget(self.status, 1)
        row.addWidget(self.progress)
        self.install = button("立即更新", "accent")
        self.details = button("查看说明")
        self.ignore = button("忽略")
        layout.addLayout(row)
        self.collapse.setCheckable(True)
        self.install.clicked.connect(self._confirm)
        self.details.clicked.connect(self._details)
        self.ignore.clicked.connect(lambda: controller.ignore_update(self.release))
        self.collapse.toggled.connect(self._collapse)
        self.setStyleSheet("QPushButton {min-height:16px; font-size:11px; padding:1px 6px; border-radius:8px;}")
        for b in (self.install, self.details, self.ignore):
            row.addWidget(b)
        controller.update_available.connect(self.show_release)
        controller.update_progress.connect(self._progress)
        controller.update_busy_changed.connect(self._busy)
        controller.update_downloaded.connect(self._downloaded)
        self.show_release(controller.available_update)

    def show_release(self, release):
        self.release = release
        self.setVisible(release is not None)
        if release is not None:
            self.collapse.setChecked(False)
            self._collapse(False)
        self._busy()

    def _collapse(self, collapsed):
        self.collapse.setText("展开" if collapsed else "收起")
        for b in (self.install, self.details, self.ignore, self.status):
            b.setVisible(not collapsed)
        self.progress.setVisible(self.controller.update_busy and not collapsed)
        if self.release:
            text = f"发现新版本 v{self.release.version}"
            brief = " ".join((self.release.notes or self.release.title)[:256].split())
            if brief and not collapsed:
                text += "  ·  " + brief
            self.summary.setToolTip(text)
            self.summary.setText(self.summary.fontMetrics().elidedText(text, Qt.ElideRight, 244))

    def _busy(self):
        busy = self.controller.update_busy
        has_digest = bool(self.release and self.release.sha256)
        self.install.setEnabled(not busy and not self.controller.offline and has_digest)
        self.install.setToolTip("" if has_digest else "缺少发布方 SHA-256，无法联网更新。请查看发布说明。")
        self.ignore.setEnabled(not busy)
        if not busy:
            self.progress.hide()
            self.status.setText("缺少 SHA-256" if self.release and not has_digest else "")

    def _progress(self, done, total, message):
        if self.controller.update_busy:
            self.progress.setVisible(not self.collapse.isChecked())
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            self.status.setText(f"{done / total:.0%}" if total else "更新中")
            self.status.setToolTip(message)

    def _details(self):
        release = self.release
        dialog = QDialog(self)
        dialog.setWindowTitle(f"v{release.version} 更新说明")
        dialog.resize(560, 380)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(release.title[:100] or f"v{release.version}", 17, GOLD, True, wrap=True))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(release.notes or "发布者未填写更新说明。")
        layout.addWidget(text)
        if is_safe_url(release.html_url):
            link = button("打开发布页 ↗")
            link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(release.html_url)))
            layout.addWidget(link)
        close = button("关闭", "primary")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()
        dialog.deleteLater()

    def _confirm(self):
        release = self.release
        if FROZEN:
            message = "下载完成后将退出助手并自动重启。个人战绩、设置和缓存会保留。"
        else:
            message = "当前为源码运行版，仅下载绿色版压缩包，保留源码目录。"
        size = f"（{release.size_bytes / 1024**2:.1f} MiB）" if release.size_bytes else ""
        verification = "将校验 SHA-256 和压缩包完整性。"
        if QUrl(release.download_url).host() == "github.com":
            verification += "直连失败时会尝试镜像下载。"
        box = QMessageBox(self)
        box.setWindowTitle(f"更新到 v{release.version}{size}")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"{message}\n\n下载来源  {QUrl(release.download_url).host()}\n{verification}")
        proceed = box.addButton("下载并更新" if FROZEN else "下载绿色版", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is proceed and self.release is release:
            self.controller.download_update(release)

    def _downloaded(self, path):
        if self.controller.main_window_hidden:
            self.controller.notice.emit(f"绿色版已下载，请完整解压到新目录。{path}")
            return
        box = QMessageBox(self)
        box.setWindowTitle("绿色版已下载")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"请将压缩包完整解压到新的可写目录。\n\n{path}")
        folder = box.addButton("打开所在文件夹", QMessageBox.AcceptRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


class _CloseConfirmDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint)
        self.setProperty("frameless", True)
        self.setWindowTitle("关闭海克斯大乱斗助手")
        self.action = None
        shell = window_shell(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(shell)
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(12)
        bar = TitleBar()
        heading = QHBoxLayout(bar)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.addWidget(emblem(24))
        heading.addWidget(label(self.windowTitle(), 17, GOLD, True), 1)
        layout.addWidget(bar)
        layout.addWidget(label("想把助手最小化到系统托盘继续后台监控，还是直接退出程序呢？"))
        self.remember = QCheckBox("记住我的选择（可在设置中随时改回每次询问）")
        self.remember.setStyleSheet(f"color:{MUTED}; font-size:12px;")
        layout.addWidget(self.remember, 0, Qt.AlignLeft)
        layout.addSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.tray_button = button("最小化到托盘", "accent")
        self.exit_button = button("直接退出", "danger")
        self.cancel_button = button("取消")
        self.tray_button.clicked.connect(lambda: self._choose("tray"))
        self.exit_button.clicked.connect(lambda: self._choose("exit"))
        self.cancel_button.clicked.connect(self.reject)
        for control, stretch in ((self.tray_button, 5), (self.exit_button, 4), (self.cancel_button, 3)):
            control.setMinimumHeight(34)
            row.addWidget(control, stretch)
        layout.addLayout(row)
        self.tray_button.setDefault(True)

    def _choose(self, action):
        self.action = action
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self, controller: AppController, overlay=None, *, register_hotkeys=True, instance=None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self._instance = instance
        shell = window_shell(self)
        self.setCentralWidget(shell)
        self.controller = c = controller
        self.setWindowTitle("海克斯大乱斗助手")
        icon = brand_icon()
        self.setWindowIcon(brand_icon("hextech_emblem.png") if icon.isNull() else icon)
        self._screen = None
        self.wide = False
        self.resize(QSize(_NARROW, 630).grownBy(self.contentsMargins()))
        self._resize_for_area(self.screen().availableGeometry())
        self.overlay = overlay or OverlayWindow(c)
        self.hud_monitor = HudMonitor(c, self)
        self.calibrator = None
        self._hidden_for_capture = []
        self._before_hide = None
        self._pending_dialog = None
        self._close_dialog = None
        self._quitting = self._tray_notified = False
        self._init_tray()
        layout = QVBoxLayout(shell)
        layout.setSpacing(0)
        layout.setContentsMargins(11, 0, 11, 1)
        self.bar = self._header()
        self.bar.drag_finished.connect(self.hud_monitor.mark_manual_position)
        self.bar.drag_finished.connect(lambda: self._resize_for_area(self.screen().availableGeometry()))
        layout.addWidget(self.bar)
        self.update_banner = UpdateBanner(c)
        layout.addWidget(self.update_banner)
        c.update_available.connect(self._notify_update)
        nav, self.nav_group = segments(("对局", "榜单", "战绩"), 34)
        nav.setStyleSheet("QPushButton#segment { font-size:13px; border-radius:13px; }")
        self.nav_buttons = self.nav_group.buttons()
        self.nav_group.idClicked.connect(self.navigate)
        layout.addWidget(nav)
        layout.addSpacing(4)
        layout.addWidget(self._connection_bar())
        layout.addSpacing(4)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        layout.addWidget(self.stack, 1)
        self.match_view = MatchView(c)
        self.tier_view = TierListView(c)
        self.history_view = HistoryView(c)
        self.pages = (self.match_view, self.tier_view, self.history_view)
        for page in self.pages:
            self.stack.addWidget(page)
        self.match_view.hero_requested.connect(self._hero)
        self.match_view.augment_requested.connect(self._augment)
        self.match_view.preview_requested.connect(self.preview_hud)
        layout.addSpacing(2)
        layout.addWidget(self._footer())
        self.settings_dialog = SettingsDialog(c, self)
        self.settings_view = self.settings_dialog.view
        self.settings_view.preview_requested.connect(self.preview_hud)
        self.settings_view.title_calibration_requested.connect(lambda: self.calibrate(titles=True))
        self.settings_view.scene_requested.connect(self._scene)
        self.right_grip = _ResizeHandle(self, True, False)
        self.bottom_grip = _ResizeHandle(self, False, True)
        self.corner_grip = _ResizeHandle(self, True, True)
        c.navigate.connect(self.navigate)
        c.toggle_overlay.connect(self.toggle_overlay)
        c.hide_all_requested.connect(self.toggle_hide_all)
        c.game_visibility_changed.connect(self._game_visibility)
        c.show_overlay_requested.connect(self.show_overlay)
        c.quit_requested.connect(self.quit_application)
        c.open_main.connect(self.open_main)
        c.calibrate_requested.connect(self.calibrate)
        c.notice.connect(self.show_notice)
        c.sync_progress.connect(self._progress)
        c.sync_busy_changed.connect(self._sync_state)
        c.ocr_finished.connect(self._ocr_result)
        c.capturing.connect(self._capture)
        c.phase_changed.connect(self._status)
        c.connection_changed.connect(self._status)
        c.mode_changed.connect(self._status)
        c.settings_changed.connect(self._settings)
        c.data_changed.connect(self._status)
        c.band_changed.connect(self._settings)
        self.overlay.visibility_changed.connect(self._overlay_state)
        self._overlay_state(self.overlay.isVisible())
        self.navigate(0)
        self._settings()
        self._status()
        c.start(register_hotkeys=register_hotkeys)
        if c.store_error:
            self.show_notice("个人战绩已停用，请先备份原库并恢复数据。")
            self.store_warning = QMessageBox(QMessageBox.Warning, "个人战绩库无法打开",
                                            c.store_error, QMessageBox.Ok, self)
            self.store_warning.setTextFormat(Qt.PlainText)
            self.store_warning.open()

    def showEvent(self, event):
        super().showEvent(event)
        self.controller.main_window_hidden = self.isMinimized()
        if self._screen is None:
            self.windowHandle().screenChanged.connect(self._watch_screen)
            self._watch_screen(self.screen())
        else:
            self._resize_for_area(self.screen().availableGeometry())

    def hideEvent(self, event):
        super().hideEvent(event)
        if self not in self._hidden_for_capture:
            self.controller.main_window_hidden = True

    def _watch_screen(self, screen):
        if self._screen:
            self._screen.availableGeometryChanged.disconnect(self._resize_for_area)
        self._screen = screen
        if screen:
            screen.availableGeometryChanged.connect(self._resize_for_area)
            self._resize_for_area(screen.availableGeometry())

    def _resize_for_area(self, area, size=None):
        if not area.isValid():
            return
        margins = self.contentsMargins()
        # 对四边一视同仁，允许投影出屏，但整个可见面板必须在工作区内。
        bounds = area.marginsAdded(margins)
        self.setMinimumSize(_MINIMUM.grownBy(margins).boundedTo(bounds.size()))
        if not self.isMaximized() and not self.isFullScreen():
            self.resize((size or self.size()).boundedTo(bounds.size()))
            x = max(bounds.left(), min(self.x(), bounds.right() + 1 - self.width()))
            y = max(bounds.top(), min(self.y(), bounds.bottom() + 1 - self.height()))
            if (x, y) != (self.x(), self.y()):
                self.move(x, y)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "corner_grip"):
            return
        self.hud_monitor.hud.refresh_dock_mask()
        panel = self.contentsRect()
        w, h = panel.width(), panel.height()
        self._fit_connection_text()
        self.right_grip.setGeometry(panel.right() - 5, panel.top() + 10, 6, max(0, h - 24))
        self.bottom_grip.setGeometry(panel.left() + 10, panel.bottom() - 5, max(0, w - 24), 6)
        self.corner_grip.setGeometry(panel.right() - 13, panel.bottom() - 13, 14, 14)
        wide = w >= 700
        if self.wide != wide:
            self.wide = wide
            self.match_view.set_wide(wide)
            self.tier_view.set_wide(wide)
            self.expand_button.setIcon(_symbol("shrink" if wide else "expand"))
            action = "收窄为伴侣模式" if wide else "展开为宽浏览模式"
            self.expand_button.setToolTip(action)
            self.expand_button.setAccessibleName(action)

    def toggle_wide(self):
        area = self.screen().availableGeometry()
        target = _NARROW if self.wide else _WIDE
        size = QSize(target, self.contentsRect().height()).grownBy(self.contentsMargins())
        self._resize_for_area(area, size)
        self.hud_monitor.redock_after_resize()

    def _header(self):
        c = self.controller
        bar = TitleBar()
        bar.setFixedHeight(40)
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        logo = emblem(22)
        glow = QGraphicsDropShadowEffect(logo, blurRadius=10, color=QColor("#AB32DADD"))
        glow.setOffset(0)
        logo.setGraphicsEffect(glow)
        row.addWidget(logo)
        row.addWidget(label("海克斯助手", 14, TEXT, True))
        self.connection = label("")
        self.connection.setFixedSize(10, 10)
        row.addWidget(self.connection)
        row.addStretch()
        self.band_button = button("")
        self.band_button.setObjectName("pill")
        self.band_button.setFixedSize(54, 23)
        self.band_button.setToolTip("切换统计分段")
        self.band_menu = QMenu(self.band_button)
        self.band_actions = {}
        for key, name in BAND_NAMES.items():
            action = self.band_menu.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, band=key: c.set_band(band))
            self.band_actions[key] = action
        self.band_button.setMenu(self.band_menu)
        row.addWidget(self.band_button)
        self.strategy_button = button("")
        self.strategy_button.setObjectName("pill")
        self.strategy_button.setFixedSize(40, 23)
        self.strategy_button.setToolTip("稳健上分优先稳定胜率，娱乐追胡偏好高上限联动。点击切换")
        self.strategy_button.clicked.connect(lambda: c.set_hud_preference(
            "strategy", "highroll" if c.settings.strategy == "balanced" else "balanced"))
        row.addWidget(self.strategy_button)

        def tool(name, tip, action):
            control = button("隐" if name == "hide" else "")
            control.setObjectName("close" if name == "close" else "tool")
            control.setFixedSize(23, 25)
            if name != "hide":
                control.setIcon(_symbol(name))
                control.setIconSize(QSize(18, 18))
            control.setAccessibleName(tip)
            control.setToolTip(tip)
            control.clicked.connect(action)
            row.addWidget(control)
            return control

        self.expand_button = tool("expand", "展开为宽浏览模式", self.toggle_wide)
        self.settings_button = tool("settings", "设置", self.open_settings)
        self.hide_button = tool("hide", "隐藏", self.toggle_hide_all)
        self.close_button = tool("close", "关闭", self.close)
        return bar

    def _connection_bar(self):
        frame = self.status_bar = QFrame()
        frame.setObjectName("connectionBar")
        frame.setFixedHeight(26)
        row = QHBoxLayout(frame)
        row.setContentsMargins(9, 2, 4, 2)
        row.setSpacing(4)
        self.connection_label = label("", 12, bold=True)
        self.connection_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.connection_label, 1)
        self.connection_action = button("")
        self.connection_action.setFixedSize(64, 21)
        self.connection_action.clicked.connect(self._connection_action)
        row.addWidget(self.connection_action)
        return frame

    def _connection_action(self):
        if self.controller.demo:
            self.controller.set_demo(False)
        else:
            self.open_settings()
            self.settings_view.open_diagnostics()

    def _fit_connection_text(self):
        text = self.controller.connection_text
        self.connection_label.setText(self.connection_label.fontMetrics().elidedText(
            text, Qt.ElideRight, self.contentsRect().width() - 112))
        self.connection_label.setToolTip(text)

    def _footer(self):
        frame = QFrame()
        frame.setObjectName("footer")
        frame.setFixedHeight(22)
        row = QHBoxLayout(frame)
        row.setContentsMargins(1, 0, 1, 0)
        row.setSpacing(5)
        self.source = label("", 11, GOLD)
        row.addWidget(self.source)
        self.message = label("", 11, MUTED)
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.message.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.message.hide()
        row.addWidget(self.message, 1)
        self.progress = QProgressBar()
        self.progress.setFixedSize(56, 4)
        self.progress.setTextVisible(False)
        row.addWidget(self.progress)
        self.keys = label("", 11, MUTED)
        self.keys.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.keys, 1)
        self._notice_timer = QTimer(self, singleShot=True, interval=5500)
        self._notice_timer.timeout.connect(self.message.hide)
        self._notice_timer.timeout.connect(self.keys.show)
        return frame

    def show_notice(self, text):
        self.message.setToolTip(text)
        # 通知首行给出操作提示，换行后的诊断信息保留在悬停详情里。
        summary = " ".join(text.partition("\n")[0].split())
        self.message.setText(self.message.fontMetrics().elidedText(summary, Qt.ElideRight, 225))
        self.keys.hide()
        self.message.show()
        self._notice_timer.start()

    def _progress(self, step, total, message):
        self.progress.setRange(0, total)
        self.progress.setValue(step)
        self.show_notice(f"{step} / {total}    {message}")

    def _sync_state(self):
        c = self.controller
        self.progress.setVisible(c.sync_busy and not c.sync_silent)
        if c.sync_busy and not c.sync_silent:
            self.progress.setRange(0, 0)
            self.show_notice("正在处理统计数据…")
        state = "同步中" if c.sync_busy else "离线样本" if c.repo.using_fallback else "已同步"
        self.source.setText(f"{c.repo.meta.patch} · {state}")
        self.source.setToolTip(c.settings.last_data_sync_at or state)

    def _status(self):
        c = self.controller
        phase = "模拟结算" if c.demo and c.phase == "EndOfGame" else PHASES.get(c.phase, c.phase)
        if not c.demo and c.game_mode:
            phase += f" · {c.game_mode}" + (" · 不自动记录" if c.is_other_mode else "")
        if c.demo or c.is_loading:
            color = AMBER
        elif c.phase in ("InProgress", "GameStart", "Augment"):
            color = CYAN
        elif c.phase == "Disconnected" and not c.lcu_connected:
            color = AMBER if c.client_window_detected else MUTED
        else:
            color = "#59E3A0"
        state = c.connection_text
        self.status_bar.setStyleSheet(
            f"QFrame#connectionBar {{background:#{'392B1D' if c.demo else '101F34'};"
            f"border:1px solid #60{color[1:]}; border-radius:7px;}}"
            f"QPushButton {{background:#25{color[1:]}; color:{color}; border:0; border-radius:5px;"
            "min-height:16px; padding:0; font-size:12px; font-weight:700;}"
            f"QPushButton:hover {{background:#48{color[1:]};}}")
        self.connection_label.setStyleSheet(f"font-size:12px; color:{color}; font-weight:700;")
        self.connection_action.setText("切回实机" if c.demo else "连接诊断")
        self._fit_connection_text()
        self.connection.setStyleSheet(f"background:{color}; border:2px solid #193048; border-radius:5px;")
        self.connection.setToolTip(f"{state} · {phase}\n海克斯助手 v{APP_VERSION} · 数据 {c.repo.meta.patch}")
        self.connection.setAccessibleName(state)
        self._update_tray_tooltip()
        self._sync_state()

    def _pause_hint(self):
        return f"局内提示已暂停，按 {self.controller.settings.hide_hotkey} 恢复"

    def _update_tray_tooltip(self):
        if self.tray:
            hint = f"\n{self._pause_hint()}" if self.hud_monitor.paused else ""
            self.tray.setToolTip(f"{self.windowTitle()}{hint}\n{self.controller.connection_text}")

    def _set_hud_paused(self, paused):
        changed = self.hud_monitor.paused != paused
        self.hud_monitor.pause(paused)
        if changed:
            self._update_tray_tooltip()
            self.controller.notice.emit(self._pause_hint() if paused else "局内提示已恢复")

    def _settings(self):
        s = self.controller.settings
        self.hide_button.setToolTip(f"隐藏或恢复全部窗口（{s.hide_hotkey}）")
        self.close_button.setToolTip({"ask": "关闭时询问", "tray": "最小化到系统托盘",
                                     "exit": "直接退出程序"}[s.close_action])
        peek = f"{s.peek_hotkey} 出装 · " if s.peek_hotkey else ""
        shortcuts = f"{peek}{s.ocr_hotkey} 识图 · {s.hide_hotkey} 隐藏"
        self.keys.setToolTip(f"{shortcuts} · {s.overlay_hotkey} 浮窗")
        self.keys.setText(shortcuts if self.keys.fontMetrics().horizontalAdvance(shortcuts) <= 234
                          else "悬停查看全局热键")
        self.tray_overlay.setText(f"显示 / 隐藏迷你浮窗（{s.overlay_hotkey}）")
        self.tray_ocr.setText(f"截屏识别海克斯（{s.ocr_hotkey}）")
        self.tray_hide.setText(f"隐藏 / 恢复全部窗口（{s.hide_hotkey}）")
        self._update_tray_tooltip()
        with QSignalBlocker(self.tray_auto_hide):
            self.tray_auto_hide.setChecked(s.hide_main_on_game_start)
        self.band_button.setText(BAND_NAMES[s.band] + " ▾")
        for band, action in self.band_actions.items():
            action.setChecked(s.band == band)
        self.strategy_button.setText("稳健" if s.strategy == "balanced" else "追胡")

    def open_settings(self):
        dialog = self.settings_dialog
        if not dialog.isVisible():
            bounds = self.screen().availableGeometry()
            dialog.resize(dialog.sizeHint().boundedTo(bounds.size()))
            pos = self.geometry().center() - dialog.rect().center()
            dialog.move(max(bounds.left(), min(pos.x(), bounds.right() - dialog.width() + 1)),
                        max(bounds.top(), min(pos.y(), bounds.bottom() - dialog.height() + 1)))
            dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def preview_hud(self):
        if not self._quitting and not self.calibrator:
            self.hud_monitor.preview_hud()

    def _scene(self):
        self.settings_dialog.hide()
        self.navigate(0)

    def _hero(self, ident):
        self.navigate(1)
        self.tier_view.show_hero(ident)

    def _augment(self, ident):
        self.navigate(1)
        self.tier_view.show_augment(ident)

    def navigate(self, index):
        self.nav_buttons[index].setChecked(True)
        self.stack.setCurrentIndex(index)

    def _ocr_result(self, matches):
        if any(m.recognized for m in matches):
            self.navigate(0)
            if self.settings_dialog.isVisible():
                self.settings_dialog.hide()
            elif not self.controller.main_window_hidden and not self.isActiveWindow():
                self.show_overlay()

    def _init_tray(self):
        c = self.controller
        menu = self.tray_menu = QMenu(self)
        menu.addAction("显示 / 隐藏主窗口", self.toggle_main)
        self.tray_overlay = menu.addAction("迷你浮窗", self.toggle_overlay)
        self.tray_ocr = menu.addAction("截屏识别", lambda: c.request_ocr())
        self.tray_preview = menu.addAction("预览游戏内直贴 HUD", self.preview_hud)
        self.tray_hide = menu.addAction("一键隐藏", self.toggle_hide_all)
        menu.addSeparator()
        self.tray_auto_hide = menu.addAction("进游戏自动隐藏主窗口")
        self.tray_auto_hide.setCheckable(True)
        self.tray_auto_hide.toggled.connect(
            lambda checked: c.set_visibility_preference("hide_main_on_game_start", checked))
        menu.addSeparator()
        menu.addAction("退出程序", self.quit_application)
        self.tray = None
        if QApplication.platformName() != "offscreen" and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.tray.setToolTip(self.windowTitle())
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.messageClicked.connect(self.open_main)
            self.tray.show()

    def _notify_update(self, release):
        if (release is None or self.tray is None or self._quitting or self.controller.phase == "InProgress"
                or (self.isVisible() and not self.isMinimized()) or self in self._hidden_for_capture):
            return
        self.tray.showMessage(
            self.windowTitle(),
            f"海克斯大乱斗助手发现新版本 v{release.version}，打开主窗口即可一键联网更新",
        )

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self.open_main()

    def toggle_main(self):
        if self.isVisible() and not self.isMinimized():
            self._hide_main()
        else:
            self.open_main()

    def _hide_main(self):
        self.controller.dismiss_ocr_overlay()
        self.settings_dialog.hide()
        self._hidden_for_capture.clear()
        self.controller.main_window_hidden = True
        # 模态窗口独立于主窗。保留尚未保存的战绩草稿，其余确认框按取消处理。
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog) and dialog.parentWidget() and dialog.parentWidget().window() is self:
            if isinstance(dialog, MatchDialog) or dialog is getattr(self, "store_warning", None):
                self._pending_dialog = dialog
                dialog.hide()
            else:
                dialog.reject()
        # 桌面没有通知区域时保留任务栏入口，避免用户无法找回窗口。
        if self.tray is None and QApplication.platformName() != "offscreen":
            self.showMinimized()
        else:
            self.hide()

    def _game_visibility(self, entering):
        self._before_hide = None
        self.hud_monitor.stop_preview()
        self._set_hud_paused(False)
        if entering:
            if self.calibrator:
                self.calibrator.reject()
            self._hide_main()
            self.overlay.hide()
        else:
            self.open_main()

    def toggle_hide_all(self):
        if self.calibrator:
            self.calibrator.reject()
        main = (self.isVisible() and not self.isMinimized()) or self in self._hidden_for_capture
        overlay = self.overlay.isVisible() or self.overlay in self._hidden_for_capture
        if main or overlay or self.hud_monitor.hud.isVisible():
            self._before_hide = (main, overlay, self.settings_dialog.isVisible())
            self._set_hud_paused(True)
            self._hide_main()
            self.overlay.hide()
            return
        restore_main, restore_overlay, settings = self._before_hide or (True, False, False)
        self._before_hide = None
        self._set_hud_paused(False)
        if self.controller.in_game:
            self.show_overlay()
            return
        if restore_main:
            self.open_main()
        if restore_overlay:
            self.overlay.show()
        if settings:
            self.open_settings()

    def show_overlay(self):
        if self._quitting or self.calibrator:
            return
        if self.overlay.collapsed:
            self.overlay.toggle_collapsed()
        self.overlay.show()

    def _capture(self, active):
        if self.controller.closed:
            return
        if active:
            self._hidden_for_capture = [w for w in (self, self.settings_dialog, self.overlay)
                                        if w.isVisible() and not w.isMinimized()
                                        and (w is not self or self.isActiveWindow() or self.settings_dialog.isVisible())]
            for window in self._hidden_for_capture:
                window.hide()
        else:
            for window in self._hidden_for_capture:
                window.setAttribute(Qt.WA_ShowWithoutActivating)
                window.show()
                if window is self.overlay:
                    self.overlay.ensure_topmost()
                else:
                    window.setAttribute(Qt.WA_ShowWithoutActivating, False)
            self._hidden_for_capture.clear()

    def _overlay_state(self, visible):
        self.settings_view.overlay_button.setChecked(visible)

    def toggle_overlay(self):
        if not self.calibrator and not self._hidden_for_capture:
            if self.overlay.isVisible():
                self.controller.dismiss_ocr_overlay()
            elif self.controller.in_game and self.hud_monitor.paused:
                self._before_hide = None
                self._set_hud_paused(False)
            self.overlay.setVisible(not self.overlay.isVisible())

    def open_main(self):
        if self._quitting or self.controller.closed:
            return
        self._before_hide = None
        self._set_hud_paused(False)
        if self.isMinimized():
            self.showNormal()
        elif self.isVisible():
            self._resize_for_area(self.screen().availableGeometry())
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if self._pending_dialog:
            self._pending_dialog.open()
            self._pending_dialog = None

    def calibrate(self, *, titles=False):
        if self.calibrator or self.controller.ocr_busy:
            return
        self.controller.calibrating = True
        self.hud_monitor.stop_preview()
        self.calibrator = RegionCalibrator(self.controller, titles=titles)
        settings_visible = self.settings_dialog.isVisible()
        self.settings_dialog.hide()
        was_visible = self.overlay.isVisible()
        self.overlay.hide()
        self.hide()

        def restore():
            self.controller.calibrating = False
            self.calibrator.deleteLater()
            self.calibrator = None
            if not self._quitting:
                self.show()
                self.overlay.setVisible(was_visible)
                if settings_visible:
                    self.open_settings()

        self.calibrator.finished.connect(restore)
        # 标定窗口已按游戏客户区或主屏定位，全屏会覆盖客户区几何。
        self.calibrator.show()
        self.calibrator.activateWindow()

    def quit_application(self):
        if not self._quitting:
            self._quitting = True
            # 更新器也可能在关闭确认框打开时请求退出，交给正在处理的 closeEvent 收尾。
            if self._close_dialog:
                self._close_dialog.reject()
            else:
                self.close()

    def _close_action(self):
        if self._quitting or self.controller.closed:
            return "exit"
        action = self.controller.settings.close_action
        if action != "ask":
            return action
        dialog = self._close_dialog = _CloseConfirmDialog(self)
        dialog.exec()
        action, remember = dialog.action, dialog.remember.isChecked()
        self._close_dialog = None
        dialog.deleteLater()
        if self._quitting or self.controller.closed:
            return "exit"
        if action and remember:
            self.controller.set_close_action(action)
        return action

    def closeEvent(self, event):
        action = self._close_action()
        if action is None:
            event.ignore()
            return
        if action == "tray":
            event.ignore()
            self._before_hide = None
            self._hide_main()
            if self.tray and not self._tray_notified and self.controller.phase != "InProgress":
                self._tray_notified = True
                self.tray.showMessage(self.windowTitle(), "助手仍在运行。双击托盘图标恢复，右键可退出程序。")
            return
        self._quitting = True
        # shutdown 会在等待后台任务时处理 Qt 事件，先停止接收新的唤醒请求。
        if self._instance is not None:
            self._instance.close()
        if self.calibrator:
            self.calibrator.reject()
        if self.tray:
            self.tray.hide()
        self.settings_dialog.close()
        self.hud_monitor.close()
        self.overlay.close()
        self.controller.shutdown()
        super().closeEvent(event)
        if QApplication.instance().thread().loopLevel():
            QApplication.exit(0)


def run_app(repo, *, demo=None, overlay=False, instance=None,
            health_check_file=None, gui_self_test=False):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("海克斯大乱斗助手")
    app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(brand_icon())
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    options = {}
    if gui_self_test:
        work = health_check_file.parent
        options = dict(settings=AppSettings(), settings_path=work / "settings.json",
                       db_path=work / "test.db", icon_dir=work / "icons")
    controller = AppController(repo, demo=demo, **options)
    window = MainWindow(controller, register_hotkeys=not gui_self_test, instance=instance)
    if instance is not None:
        instance.activated.connect(window.open_main)
    window.show()
    if overlay:
        window.overlay.show()
    if health_check_file is not None:
        def ready():
            if controller.closed or window._quitting:
                return
            if gui_self_test:
                if (app.platformName() != "offscreen" or not window.isVisible() or controller.store_error
                        or any(brand_icon(name).pixmap(64).isNull()
                               for name in ("hextech_icon.ico", "hextech_emblem.png"))):
                    app.exit(1)
                    return
                window._hide_main()
                # 第二个真实进程必须通过管道唤醒刚隐藏的主窗。留出 ACK 送达时间。
                def activated():
                    QTimer.singleShot(100, window, lambda: app.exit(0 if window.isVisible() else 1))

                instance.activated.connect(activated)
                QTimer.singleShot(15000, window, lambda: app.exit(1))
            try:
                # 每个更新事务使用独立的新文件，禁止覆盖已有文件或链接。
                with health_check_file.open("xb") as marker:
                    marker.write(b"OK")
            except OSError:
                app.exit(1)

        QTimer.singleShot(0, window, ready)
    try:
        return app.exec()
    finally:
        window.quit_application()
        controller.shutdown()
