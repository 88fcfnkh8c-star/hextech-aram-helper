"""桌面应用外壳、六个导航页与独立浮窗的生命周期。"""

from PySide6.QtCore import QPoint, QSignalBlocker, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSizePolicy, QStackedWidget,
    QSystemTrayIcon, QVBoxLayout, QWidget,
)

from ..config import APP_VERSION, FROZEN, is_safe_url
from .app_controller import AppController
from .overlay_window import OverlayWindow
from .region_calibrator import RegionCalibrator
from .theme import (
    BAND_NAMES, CYAN, GOLD, MUTED, PHASES, TEXT, apply_theme, apply_windows_dark_titlebar,
    badge, brand_icon, button, emblem, label,
)
from .views.augment_picker_view import AugmentPickerView
from .views.champ_select_view import ChampSelectView
from .views.history_view import HistoryView, MatchDialog
from .views.live_match_view import LiveMatchView
from .views.settings_view import SettingsView
from .views.tier_list_view import TierListView

_PAGES = (("选人监控", ChampSelectView), ("海克斯推荐", AugmentPickerView),
          ("局内监控", LiveMatchView), ("英雄胜率榜", TierListView),
          ("个人战绩", HistoryView), ("设置与数据", SettingsView))
_MINIMUM = QSize(820, 540)


def _symbol(index):
    pixmap = QPixmap(72, 72)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.scale(3, 3)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(GOLD), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def path(*points):
        p.drawPolyline(QPolygon([QPoint(x, y) for x, y in points]))

    if index == 0:
        p.drawEllipse(8, 3, 8, 8)
        path((3, 20), (5, 15), (12, 13), (19, 15), (21, 20))
    elif index == 1:
        path((8, 6), (12, 2), (16, 6), (12, 10), (8, 6))
        path((2, 13), (6, 9), (10, 13), (6, 19), (2, 13))
        path((14, 13), (18, 9), (22, 13), (18, 19), (14, 13))
    elif index == 2:
        path((2, 13), (6, 13), (10, 4), (14, 20), (17, 10), (19, 13), (22, 13))
    elif index == 3:
        path((3, 20), (3, 12), (8, 12), (8, 5), (15, 5), (15, 9), (21, 9), (21, 20), (3, 20))
        p.drawLine(8, 12, 8, 20)
        p.drawLine(15, 9, 15, 20)
    elif index == 4:
        p.drawEllipse(3, 3, 18, 18)
        path((12, 7), (12, 12), (16, 15))
    else:
        path((12, 1), (21, 6), (21, 17), (12, 23), (3, 17), (3, 6), (12, 1))
        if index == 5:
            p.drawEllipse(8, 8, 8, 8)
        else:
            p.setBrush(QColor(CYAN))
            p.drawPolygon(QPolygon([QPoint(12, 5), QPoint(17, 11), QPoint(12, 19), QPoint(7, 11)]))
    p.end()
    return QIcon(pixmap)


class UpdateBanner(QFrame):
    """显示可收起的更新提示，查看详情、下载与重启均由玩家主动触发。"""

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setObjectName("highlight")
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 7, 20, 7)
        self.summary = label("", 14, GOLD, True)
        self.summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.summary, 1)
        self.status = label("", 12, CYAN)
        self.progress = QProgressBar()
        self.progress.setFixedSize(130, 8)
        self.progress.setTextVisible(False)
        row.addWidget(self.status)
        row.addWidget(self.progress)
        self.install = button("立即更新", "accent")
        self.details = button("查看说明")
        self.ignore = button("忽略")
        self.collapse = button("收起")
        self.collapse.setCheckable(True)
        self.install.clicked.connect(self._confirm)
        self.details.clicked.connect(self._details)
        self.ignore.clicked.connect(lambda: controller.ignore_update(self.release))
        self.collapse.toggled.connect(self._collapse)
        for b in (self.install, self.details, self.ignore, self.collapse):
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
        padding = 2 if collapsed else 7
        self.layout().setContentsMargins(20, padding, 20, padding)
        self.collapse.setStyleSheet("padding: 1px 10px; min-height: 17px;" if collapsed else "")
        self.collapse.setText("展开" if collapsed else "收起")
        for b in (self.install, self.details, self.ignore):
            b.setVisible(not collapsed)
        if self.release:
            text = f"发现新版本 v{self.release.version}"
            brief = " ".join((self.release.notes or self.release.title)[:256].split())
            if brief and not collapsed:
                text += "  ·  " + (brief if len(brief) <= 32 else brief[:31] + "…")
            self.summary.setText(text)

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
            self.progress.show()
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            self.status.setText(f"{message}  {done / total:.0%}" if total else message)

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


class MainWindow(QMainWindow):
    def __init__(self, controller: AppController, overlay=None, *, register_hotkeys=True):
        super().__init__()
        self.controller = c = controller
        self.setWindowTitle("海克斯大乱斗助手")
        icon = brand_icon()
        self.setWindowIcon(_symbol(6) if icon.isNull() else icon)
        self.resize(980, 640)
        self._screen = None
        self._resize_for_area(self.screen().availableGeometry())
        self.overlay = overlay or OverlayWindow(c)
        self.calibrator = None
        self._hidden_for_capture = []
        self._before_hide = None
        self._pending_dialog = None
        self._quitting = self._tray_notified = False
        self._init_tray()
        shell = QWidget()
        shell.setObjectName("shell")
        # 小屏幕下保留完整工具栏和侧栏，通过滚动访问超出的内容。
        shell.setMinimumSize(_MINIMUM)
        viewport = QScrollArea()
        viewport.setWidgetResizable(True)
        viewport.setWidget(shell)
        self.setCentralWidget(viewport)
        layout = QVBoxLayout(shell)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._header())
        self.update_banner = UpdateBanner(c)
        layout.addWidget(self.update_banner)
        c.update_available.connect(self._notify_update)
        body = QHBoxLayout()
        body.setSpacing(0)
        layout.addLayout(body, 1)
        body.addWidget(self._sidebar())
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.pages = []
        for _, page_type in _PAGES:
            page = page_type(c)
            self.pages.append(page)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setViewportMargins(14, 12, 12, 10)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.champ_view, self.picker_view, self.live_view, self.tier_view, self.history_view, self.settings_view = self.pages
        layout.addWidget(self._footer())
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
        c.mode_changed.connect(self._status)
        c.settings_changed.connect(self._settings)
        c.data_changed.connect(self._status)
        c.band_changed.connect(self._settings)
        self.overlay.visibility_changed.connect(self._overlay_state)
        self._overlay_state(self.overlay.isVisible())
        self.navigate(0)
        self._settings()
        self._status()
        self._sync_state()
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
            apply_windows_dark_titlebar(self)
            self.windowHandle().screenChanged.connect(self._watch_screen)
            self._watch_screen(self.screen())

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

    def _resize_for_area(self, area):
        available = (area.size() - QSize(16, 48)).expandedTo(QSize(1, 1))
        self.setMinimumSize(_MINIMUM.boundedTo(available))
        if not self.isMaximized():
            self.resize(self.size().boundedTo(available))

    def _header(self):
        c = self.controller
        frame = QFrame()
        frame.setObjectName("mast")
        frame.setFixedHeight(46)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 5, 12, 5)
        row.setSpacing(7)
        row.addWidget(emblem(26))
        row.addWidget(label("海克斯大乱斗助手", 16, TEXT, True))
        row.addSpacing(3)
        self.connection = badge("", CYAN)
        self.phase_label = badge("")
        row.addWidget(self.connection)
        row.addWidget(self.phase_label)
        row.addStretch()
        row.addWidget(label("分段", 13, MUTED))
        self.band_combo = QComboBox()
        for key, name in BAND_NAMES.items():
            self.band_combo.addItem(name, key)
        self.band_combo.setFixedWidth(82)
        self.band_combo.currentIndexChanged.connect(lambda: c.set_band(self.band_combo.currentData()))
        row.addWidget(self.band_combo)
        self.demo_button = button("演练模式")
        self.demo_button.setCheckable(True)
        self.demo_button.clicked.connect(c.set_demo)
        row.addWidget(self.demo_button)
        self.overlay_button = button("")
        self.overlay_button.setCheckable(True)
        self.overlay_button.clicked.connect(self.toggle_overlay)
        row.addWidget(self.overlay_button)
        self.sync_button = button("同步数据", "primary")
        self.sync_button.clicked.connect(c.sync_data)
        row.addWidget(self.sync_button)
        self.hide_button = button("隐藏")
        self.hide_button.clicked.connect(self.toggle_hide_all)
        row.addWidget(self.hide_button)
        return frame

    def _sidebar(self):
        c = self.controller
        frame = QFrame()
        frame.setObjectName("rail")
        frame.setFixedWidth(134)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(7, 12, 7, 10)
        layout.setSpacing(4)
        self.nav_group = QButtonGroup(self)
        self.nav_buttons = []
        for i, (title, _) in enumerate(_PAGES):
            if i in (0, 3):
                if i:
                    layout.addSpacing(6)
                layout.addWidget(label("   对局助手" if not i else "   数据与工具", 12, MUTED, True))
            b = button("  " + title)
            b.setIcon(_symbol(i))
            b.setIconSize(QSize(17, 17))
            b.setCheckable(True)
            b.setObjectName("nav")
            self.nav_group.addButton(b, i)
            self.nav_buttons.append(b)
            layout.addWidget(b)
        self.nav_group.idClicked.connect(self.navigate)
        layout.addStretch()
        self.scenes = QWidget()
        box = QVBoxLayout(self.scenes)
        box.setSpacing(4)
        box.setContentsMargins(2, 0, 2, 0)
        box.addWidget(label("   演练场景", 12, CYAN, True))
        self.scene_buttons = []
        for title, action, page in (("选人", c.demo_select, 0), ("海克斯三选一", c.demo_draw, 1),
                                    ("局内混战", c.demo_live, 2), ("模拟结算", c.demo_end, 2)):
            b = button(title)
            b.clicked.connect(lambda checked=False, fn=action, index=page: self._scene(fn, index))
            box.addWidget(b)
            self.scene_buttons.append(b)
        layout.addWidget(self.scenes)
        return frame

    def _footer(self):
        frame = QFrame()
        frame.setObjectName("footer")
        frame.setFixedHeight(26)
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 2, 12, 2)
        self.source = label("", 12, GOLD)
        row.addWidget(self.source)
        self.message = label("", 12, MUTED)
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addSpacing(8)
        row.addWidget(self.message, 1)
        self.progress = QProgressBar()
        self.progress.setFixedSize(88, 5)
        self.progress.setTextVisible(False)
        row.addWidget(self.progress)
        self.keys = label("", 12, MUTED)
        row.addWidget(self.keys)
        return frame

    def show_notice(self, text):
        self.message.setText(text)
        self.message.setToolTip(text)

    def _progress(self, step, total, message):
        self.progress.setRange(0, total)
        self.progress.setValue(step)
        self.show_notice(f"{step} / {total}    {message}")

    def _sync_state(self):
        c = self.controller
        self.progress.setVisible(c.sync_busy and not c.sync_silent)
        self.sync_button.setEnabled(not c.sync_busy and not c.offline)
        if c.offline:
            self.sync_button.setToolTip("离线模式不访问外网，可在设置中导入离线包")
        if c.sync_busy and not c.sync_silent:
            self.progress.setRange(0, 0)
            self.show_notice("正在处理统计数据…")

    def _status(self):
        c = self.controller
        self.connection.setText("演练中" if c.demo else "未连接" if c.phase == "Disconnected" else "已连接")
        phase = "模拟结算" if c.demo and c.phase == "EndOfGame" else PHASES[c.phase]
        if not c.demo and c.game_mode:
            phase = f"{c.game_mode} · 不自动记录" if c.is_other_mode else f"{phase} · {c.game_mode}"
        self.phase_label.setText(phase)
        self.phase_label.setToolTip(phase)
        self.demo_button.setChecked(c.demo)
        self.scenes.setVisible(c.demo)
        self.source.setText(f"{c.repo.meta.patch}   ·   {'离线样本' if c.repo.using_fallback else '完整缓存'}")

    def _settings(self):
        s = self.controller.settings
        self.overlay_button.setText("浮窗")
        self.overlay_button.setToolTip(f"显示或隐藏迷你浮窗（{s.overlay_hotkey}）")
        self.hide_button.setToolTip(f"隐藏或恢复全部窗口（{s.hide_hotkey}）")
        shortcuts = f"{s.ocr_hotkey} 识图  ·  {s.overlay_hotkey} 浮窗  ·  {s.hide_hotkey} 隐藏"
        self.keys.setToolTip(shortcuts)
        self.keys.setText(shortcuts if self.keys.fontMetrics().horizontalAdvance(shortcuts) <= 450
                          else "悬停查看全局热键")
        self.tray_overlay.setText(f"显示 / 隐藏迷你浮窗（{s.overlay_hotkey}）")
        self.tray_ocr.setText(f"截屏识别海克斯（{s.ocr_hotkey}）")
        self.tray_hide.setText(f"一键隐藏全部（{s.hide_hotkey}）")
        with QSignalBlocker(self.tray_auto_hide):
            self.tray_auto_hide.setChecked(s.hide_main_on_game_start)
        with QSignalBlocker(self.band_combo):
            self.band_combo.setCurrentIndex(self.band_combo.findData(s.band))

    def _scene(self, action, index):
        action()
        self.navigate(index)

    def navigate(self, index):
        self.nav_buttons[index].setChecked(True)
        self.stack.setCurrentIndex(index)

    def _ocr_result(self, matches):
        if any(m.matched for m in matches):
            self.navigate(1)
            if not self.controller.main_window_hidden and not self.isActiveWindow():
                self.show_overlay()

    def _init_tray(self):
        c = self.controller
        menu = self.tray_menu = QMenu(self)
        menu.addAction("显示 / 隐藏主窗口", self.toggle_main)
        self.tray_overlay = menu.addAction("迷你浮窗", self.toggle_overlay)
        self.tray_ocr = menu.addAction("截屏识别", lambda: c.request_ocr())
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
            self.toggle_main()

    def toggle_main(self):
        if self.isVisible() and not self.isMinimized():
            self._hide_main()
        else:
            self.open_main()

    def _hide_main(self):
        self.controller.dismiss_ocr_overlay()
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
        if main or overlay:
            self._before_hide = (main, overlay)
            self._hide_main()
            self.overlay.hide()
            return
        restore_main, restore_overlay = self._before_hide or (True, False)
        self._before_hide = None
        if self.controller.in_game:
            self.show_overlay()
            return
        if restore_main:
            self.open_main()
        if restore_overlay:
            self.overlay.show()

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
            self._hidden_for_capture = [w for w in (self, self.overlay)
                                        if w.isVisible() and not w.isMinimized()
                                        and (w is self.overlay or self.isActiveWindow())]
            for window in self._hidden_for_capture:
                window.hide()
        else:
            for window in self._hidden_for_capture:
                window.setAttribute(Qt.WA_ShowWithoutActivating)
                window.show()
                if window is self:
                    window.setAttribute(Qt.WA_ShowWithoutActivating, False)
            self._hidden_for_capture.clear()

    def _overlay_state(self, visible):
        self.overlay_button.setChecked(visible)

    def toggle_overlay(self):
        if not self.calibrator and not self._hidden_for_capture:
            if self.overlay.isVisible():
                self.controller.dismiss_ocr_overlay()
            self.overlay.setVisible(not self.overlay.isVisible())

    def open_main(self):
        self._before_hide = None
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        if self._pending_dialog:
            self._pending_dialog.open()
            self._pending_dialog = None

    def calibrate(self):
        if self.calibrator or self.controller.ocr_busy:
            return
        self.controller.calibrating = True
        self.calibrator = RegionCalibrator(self.controller)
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

        self.calibrator.finished.connect(restore)
        self.calibrator.showFullScreen()
        self.calibrator.activateWindow()

    def quit_application(self):
        if not self._quitting:
            self._quitting = True
            self.close()

    def closeEvent(self, event):
        if self.controller.settings.close_to_tray and not self._quitting and not self.controller.closed:
            event.ignore()
            self._before_hide = None
            self._hide_main()
            if self.tray and not self._tray_notified and self.controller.phase != "InProgress":
                self._tray_notified = True
                self.tray.showMessage(self.windowTitle(), "助手仍在运行。双击托盘图标恢复，右键可退出程序。")
            return
        self._quitting = True
        if self.calibrator:
            self.calibrator.reject()
        if self.tray:
            self.tray.hide()
        self.overlay.close()
        self.controller.shutdown()
        super().closeEvent(event)
        if QApplication.instance().thread().loopLevel():
            QApplication.exit(0)


def run_app(repo, *, demo=None, overlay=False):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("海克斯大乱斗助手")
    app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(brand_icon())
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    controller = AppController(repo, demo=demo)
    window = MainWindow(controller)
    window.show()
    if overlay:
        window.overlay.show()
    try:
        return app.exec()
    finally:
        window.quit_application()
        controller.shutdown()
