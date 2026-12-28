"""局内辅助、热键、对局显隐、托盘、识别区域与本地数据管理。"""

import re
from datetime import datetime
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from ...config import (
    APP_VERSION, ARAMHEX_LICENSE, ARAMHEX_LICENSE_URL, ARAMHEX_SOURCE,
    DEFAULT_UPDATE_SOURCE, FROZEN, UPDATE_CHECK_MINUTES_RANGE, normalize_update_source,
)
from ..theme import (
    AMBER, CYAN, GOLD, MUTED, TEXT, TitleBar, badge, button, card, emblem, label, segments, window_shell,
)


def _local_time(timestamp):
    try:
        return datetime.fromisoformat(timestamp).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _column(frame):
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(6)
    return layout


def _feedback(text):
    """为错误消息中的连续英文或网址提供换行点，避免撑宽双栏。"""
    return re.sub(r"([!-~]{14})(?=[!-~])", "\\1\u200b", text)


class SettingsView(QWidget):
    preview_requested = Signal()
    scene_requested = Signal()
    title_calibration_requested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        nav, self.tab_group = segments(("游戏 HUD", "热键与识别", "数据与更新", "演练与声明"), 34)
        layout.addWidget(nav)
        self.tabs = QStackedWidget()
        layout.addWidget(self.tabs, 1)
        self.tab_group.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda index: self.tab_group.button(index).setChecked(True))
        for cards in ((self._hud(), self._diagnostics(), self._visibility()),
                      (self._preferences(), self._ocr()),
                      (self._sync_options(), self._data(), self._update_options()),
                      (self._demo(), self._source())):
            page = QWidget()
            column = QVBoxLayout(page)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(10)
            for widget in cards:
                column.addWidget(widget)
            column.addStretch()
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            self.tabs.addWidget(scroll)
        self.tabs.currentChanged.connect(self._auto_diagnostics)
        footer = QHBoxLayout()
        self.feedback = label("设置自动保存到本机", 12, MUTED, wrap=True)
        footer.addWidget(self.feedback, 1)
        self.quit_button = button("退出程序", "danger")
        self.quit_button.clicked.connect(lambda: controller.quit_requested.emit())
        footer.addWidget(self.quit_button)
        layout.addLayout(footer)
        controller.notice.connect(self._notice)
        controller.mode_changed.connect(self._demo_mode)
        self._demo_mode()
        controller.settings_changed.connect(self.refresh_settings)
        controller.hotkey_error_changed.connect(self._hotkey_hint)
        controller.data_changed.connect(self.refresh_data)
        controller.band_changed.connect(self.refresh_data)
        controller.sync_busy_changed.connect(self._busy_changed)
        controller.update_busy_changed.connect(self._update_busy)
        controller.update_status_changed.connect(self._update_status)
        self.refresh_settings()
        self.refresh_data()
        self._update_status(controller.update_status)

    def _notice(self, text):
        self.feedback.setToolTip(text)
        text = text.partition("\n")[0]
        self.feedback.setText(_feedback(text if len(text) <= 48 else text[:46] + "…"))

    def _demo(self):
        frame = card()
        layout = _column(frame)
        row = QHBoxLayout()
        row.addWidget(label("实战演练", 15, GOLD, True))
        row.addStretch()
        self.demo_button = QCheckBox("开启演练模式")
        self.demo_button.toggled.connect(self.controller.set_demo)
        row.addWidget(self.demo_button)
        layout.addLayout(row)
        layout.addWidget(label("演练仅在本次运行生效，期间暂停实机监控与自动同步。模拟结算需手动保存。",
                               12, MUTED, wrap=True))
        self.scene_controls = QWidget()
        grid = QGridLayout(self.scene_controls)
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setSpacing(8)
        c = self.controller
        self.scene_buttons = []
        for col, (title, action) in enumerate((("选人", c.demo_select), ("三选一", c.demo_draw),
                                               ("局内", c.demo_live), ("模拟结算", c.demo_end))):
            control = button(title, "accent" if col == 1 else "")
            control.clicked.connect(lambda checked=False, fn=action: self._scene(fn))
            grid.addWidget(control, 0, col)
            self.scene_buttons.append(control)
        self.scenarios = {}
        for index, (title, action, choices) in enumerate((
            ("己方阵容", c.demo_select, (("mage", "五法师"), ("marksman", "五射手"), ("balanced", "均衡"))),
            ("敌方威胁", c.demo_live, (("ap", "重法术"), ("tank", "重坦"), ("healing", "高回复"))),
        ), 1):
            grid.addWidget(label(title, 12, MUTED), index, 0)
            for col, (key, name) in enumerate(choices, 1):
                control = button(name)
                control.clicked.connect(lambda checked=False, fn=action, arg=key: self._scene(fn, arg))
                grid.addWidget(control, index, col)
                self.scenarios[key] = control
        layout.addWidget(self.scene_controls)
        return frame

    def _demo_mode(self):
        with QSignalBlocker(self.demo_button):
            self.demo_button.setChecked(self.controller.demo)
        self.scene_controls.setEnabled(self.controller.demo)

    def _scene(self, action, *args):
        action(*args)
        self.scene_requested.emit()

    def _hud(self):
        frame = card(highlight=True)
        layout = _column(frame)
        header = QHBoxLayout()
        header.addWidget(label("局内辅助", 15, GOLD, True))
        self.hud_hint = label("", 12, MUTED, wrap=True)
        self.hud_hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.hud_hint, 1)
        layout.addLayout(header)

        self.hud_controls = {}
        switches = QGridLayout()
        for index, (key, title, tip) in enumerate((
            ("hud_auto_scan", "后台自动扫卡", "仅在游戏位于前台时扫描三张或四张卡片的标题。"),
            ("hud_overlay_enabled", "卡片直贴 HUD", "把推荐直接贴在卡片旁，鼠标点击可穿透。"),
            ("corner_trigger_enabled", "悬停角落看出装", "鼠标移入指定角落时显示出装，移开 1.8 秒后收起。"),
            ("dock_to_client", "吸附到客户端右侧", "右侧空间不足时贴左侧。手动拖动后暂停跟随。"),
        )):
            check = QCheckBox(title)
            check.setToolTip(tip)
            check.toggled.connect(lambda enabled, name=key: self._save_hud(name, enabled))
            self.hud_controls[key] = check
            setattr(self, key, check)
            switches.addWidget(check, *divmod(index, 2), Qt.AlignLeft)
        layout.addLayout(switches)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        options = (
            ("strategy", "推荐策略", (("balanced", "稳健上分"), ("highroll", "娱乐追胡"))),
            ("hud_label_position", "贴片位置", (("inside_bottom", "卡内空白处（推荐）"),
                                               ("above", "卡片上方"), ("below", "卡片下方"),
                                               ("inside_top", "卡内顶部"))),
            ("hud_background_mode", "背景档位", (("transparent", "透明"), ("translucent", "半透明"),
                                                     ("solid", "实底"))),
            ("corner_position", "悬停位置", (("top_right", "右上角"), ("top_left", "左上角"))),
        )
        for index, (key, title, choices) in enumerate(options):
            row, col = divmod(index, 2)
            combo = QComboBox()
            combo.setAccessibleName(title)
            for value, caption in choices:
                combo.addItem(caption, value)
            combo.currentIndexChanged.connect(
                lambda _, name=key, box=combo: self._save_hud(name, box.currentData()))
            self.hud_controls[key] = combo
            setattr(self, key, combo)
            grid.addWidget(label(title, 13, MUTED), row, 2 * col)
            grid.addWidget(combo, row, 2 * col + 1)
            grid.setColumnStretch(2 * col + 1, 1)
        layout.addLayout(grid)
        self.preview_button = button("预览游戏内直贴 HUD", "accent")
        self.preview_button.setToolTip("显示三张贴片和出装抽屉 5 秒，再点一次结束预览")
        self.preview_button.clicked.connect(self.preview_requested.emit)
        layout.addWidget(self.preview_button)
        return frame

    def _diagnostics(self):
        self.diagnostic_card = frame = card()
        layout = _column(frame)
        header = QHBoxLayout()
        header.addWidget(label("连接诊断", 15, GOLD, True))
        header.addStretch()
        self.diagnostic_time = label("仅检测本机", 11, MUTED)
        header.addWidget(self.diagnostic_time)
        self.refresh_diagnostics = button("刷新诊断", "accent")
        self.refresh_diagnostics.clicked.connect(self._refresh_diagnostics)
        header.addWidget(self.refresh_diagnostics)
        layout.addLayout(header)
        self.diagnostic_rows = {}
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setVerticalSpacing(5)
        for index, (key, title) in enumerate((
            ("client", "LOL 客户端窗口"), ("lcu", "LCU 接口"), ("game", "LOL 局内游戏窗口"),
            ("live", "Live Client 2999"), ("ocr", "WinRT 中文 OCR"),
        )):
            grid.addWidget(label(title, 12, TEXT), index, 0, Qt.AlignTop)
            detail = label("●  检测中…", 12, MUTED, wrap=True)
            detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(detail, index, 1)
            self.diagnostic_rows[key] = detail
        layout.addLayout(grid)
        self._last_diagnostic = -float("inf")
        self._diagnostic_results = {}
        self._slow_checks = QTimer(self, interval=850, singleShot=True)
        self._slow_checks.timeout.connect(self._show_slow_checks)
        self.controller.diagnostics_progress.connect(self._show_diagnostics)
        self.controller.diagnostics_ready.connect(self._diagnostics_ready)
        return frame

    def showEvent(self, event):
        super().showEvent(event)
        # 截图结束时只是恢复原窗口，避免与正在执行的识图争用 OCR 引擎。
        if not self.window().testAttribute(Qt.WA_ShowWithoutActivating):
            self._auto_diagnostics()

    def open_diagnostics(self):
        self.tabs.setCurrentIndex(0)
        self.tabs.currentWidget().ensureWidgetVisible(self.diagnostic_card)
        self._auto_diagnostics()

    def _auto_diagnostics(self):
        # 弹窗显示、切回首个标签和主窗定位卡片可能在同一次点击里发生。
        if self.isVisible() and self.tabs.currentIndex() == 0 and monotonic() - self._last_diagnostic >= .5:
            self._refresh_diagnostics()

    def _refresh_diagnostics(self):
        if self.controller.closed or self.controller.diagnostics_busy:
            return
        self._last_diagnostic = monotonic()
        self._diagnostic_results.clear()
        for widget in self.diagnostic_rows.values():
            widget.setText("●  检测中…")
            widget.setToolTip("")
            widget.setStyleSheet(f"font-size:12px; color:{MUTED};")
        self.refresh_diagnostics.setEnabled(False)
        self.diagnostic_time.setText("正在检测…")
        self._slow_checks.start()
        self.controller.refresh_diagnostics()

    def _show_slow_checks(self):
        # 极慢的本机接口或 OCR 冷启动仍可稍后回填，不把超时误报为未连接。
        self._show_diagnostics({key: (False, "响应较慢，仍在检测…")
                                for key in self.diagnostic_rows if key not in self._diagnostic_results})

    def _diagnostics_ready(self, rows):
        self._slow_checks.stop()
        self.refresh_diagnostics.setEnabled(True)
        self.diagnostic_time.setText(datetime.now().strftime("%H:%M:%S"))
        self._show_diagnostics(rows)

    def _show_diagnostics(self, rows):
        for key, (status, detail) in rows.items():
            if self._diagnostic_results.get(key) == (status, detail):
                continue
            self._diagnostic_results[key] = status, detail
            widget = self.diagnostic_rows[key]
            color = {True: "#59E3A0", False: AMBER, None: MUTED}[status]
            widget.setStyleSheet(f"font-size:12px; color:{color};")
            lines = [line if widget.fontMetrics().horizontalAdvance(line) <= 300 else _feedback(line)
                     for line in detail.splitlines()]
            widget.setText("●  " + "\n".join(lines))
            widget.setToolTip(detail)

    def _hud_hint(self, error=""):
        self.peek_hint.setText(error)
        self.peek_hint.setVisible(bool(error))
        self.hud_hint.setText(_feedback(error) if error else "前台扫卡支持三选一和四选一，贴片不影响点击。")
        self.hud_hint.setStyleSheet(f"color: {AMBER if error else MUTED}; font-size: 12px;")

    def _save_hud(self, name, value):
        error = self.controller.set_hud_preference(name, value)
        if error:
            self.refresh_settings()
        self._hud_hint(error)

    def _preferences(self):
        frame = card()
        layout = _column(frame)
        layout.addWidget(label("全局热键与浮窗", 15, GOLD, True))
        inputs = QGridLayout()
        inputs.setHorizontalSpacing(9)
        inputs.setVerticalSpacing(3)
        inputs.setColumnStretch(1, 1)
        self.peek_hotkey = QComboBox()
        self.peek_hotkey.addItem("禁用", "")
        for i in range(1, 12):
            self.peek_hotkey.addItem(f"F{i}", f"F{i}")
        self.hud_controls["peek_hotkey"] = self.peek_hotkey
        self.peek_hotkey.currentIndexChanged.connect(
            lambda: self._save_hud("peek_hotkey", self.peek_hotkey.currentData()))
        inputs.addWidget(label("按住看出装", 13, MUTED), 0, 0)
        inputs.addWidget(self.peek_hotkey, 0, 1)
        self._shown_keys = None
        self.ocr_hotkey = QLineEdit()
        self.overlay_hotkey = QLineEdit()
        self.hide_hotkey = QLineEdit()
        for i, (name, edit) in enumerate((("截图识别", self.ocr_hotkey), ("切换浮窗", self.overlay_hotkey),
                                         ("一键隐藏", self.hide_hotkey)), 1):
            inputs.addWidget(label(name, 13, MUTED), i, 0)
            inputs.addWidget(edit, i, 1)
            edit.setMaxLength(48)
            edit.setAccessibleName(name)
            edit.textChanged.connect(edit.setToolTip)
            edit.editingFinished.connect(self._apply_hotkeys)
        layout.addLayout(inputs)
        self.peek_hint = label("", 12, AMBER, wrap=True)
        self.peek_hint.hide()
        layout.addWidget(self.peek_hint)
        self.hotkey_hint = label("", 12, MUTED, wrap=True)
        layout.addWidget(self.hotkey_hint)
        layout.addStretch()
        row = QHBoxLayout()
        row.addWidget(label("浮窗透明度"))
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(30, 100)
        self.opacity.valueChanged.connect(lambda value: self.controller.set_opacity(value / 100))
        row.addWidget(self.opacity, 1)
        self.opacity_value = label("", 13, CYAN, True)
        self.opacity_value.setMinimumWidth(43)
        row.addWidget(self.opacity_value)
        layout.addLayout(row)
        return frame

    def _hotkey_hint(self, error=""):
        self.hotkey_hint.setText(_feedback(error) + "。按回车重试。" if error else "输入 F8、Alt+Q 等快捷键，按回车应用。")
        self.hotkey_hint.setStyleSheet(f"color: {AMBER if error else MUTED}; font-size: 12px;")

    def _apply_hotkeys(self):
        keys = tuple(edit.text().strip() for edit in (self.ocr_hotkey, self.overlay_hotkey, self.hide_hotkey))
        # 启动时若有键位被占用，解除占用后可直接按回车重试原配置。
        if keys != self._shown_keys or self.controller.hotkey_error:
            self.controller.set_hotkeys(*keys)

    def _visibility(self):
        frame = card(highlight=True)
        layout = _column(frame)
        layout.addWidget(label("游戏内隐藏与托盘", 15, GOLD, True))
        row = QHBoxLayout()
        row.addWidget(label("关闭主窗口时", 13, MUTED))
        combo = self.close_action_combo = QComboBox()
        combo.setAccessibleName("关闭主窗口时")
        for action, title in (("ask", "每次关闭时询问"), ("tray", "最小化到系统托盘"), ("exit", "直接退出程序")):
            combo.addItem(title, action)
        combo.currentIndexChanged.connect(lambda: self.controller.set_close_action(combo.currentData()))
        row.addWidget(combo, 1)
        layout.addLayout(row)
        self.visibility_checks = {}
        for key, title in (
            ("hide_main_on_game_start", "进游戏自动隐藏主窗口"),
            ("show_overlay_on_game_start", "进游戏自动显示迷你浮窗"),
            ("restore_main_on_game_end", "对局结束自动恢复主窗口"),
        ):
            check = QCheckBox(title)
            check.toggled.connect(lambda enabled, name=key: self.controller.set_visibility_preference(name, enabled))
            layout.addWidget(check, 0, Qt.AlignmentFlag.AlignLeft)
            self.visibility_checks[key] = check
            setattr(self, key, check)
        self.overlay_button = button("迷你浮窗")
        self.overlay_button.setCheckable(True)
        self.overlay_button.clicked.connect(self.controller.toggle_overlay.emit)
        layout.addWidget(self.overlay_button)
        layout.addWidget(label("双击托盘图标可恢复主窗口。按住出装键时显示抽屉，角落热区为 48 × 48 逻辑像素，移出 1.8 秒后收起。",
                               12, MUTED, wrap=True))
        return frame

    def _ocr(self):
        frame = card()
        layout = _column(frame)
        row = QHBoxLayout()
        row.addWidget(label("整卡识别与校准", 15, GOLD, True))
        row.addStretch()
        self.auto_ocr = QCheckBox("旧版定时识别")
        self.auto_ocr.setToolTip("仅在关闭「后台自动扫卡」时生效。旧版定时识别与截图热键共用下方整卡选区。")
        self.auto_ocr.toggled.connect(self.controller.set_auto_ocr)
        row.addWidget(self.auto_ocr)
        layout.addLayout(row)
        layout.addWidget(label("默认自动适配三卡和四卡。整卡和标题可分别手动校准为固定三框。", 12, MUTED, wrap=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for index, name in enumerate(("选区", "左边距", "上边距", "宽度", "高度")):
            grid.addWidget(label(name, 12, MUTED), 0, index)
        self.region_labels = []
        for i in range(1, 4):
            grid.addWidget(label(f"卡片 {i}", 13, CYAN), i, 0)
            values = [label("", 13) for _ in range(4)]
            for j, value in enumerate(values, 1):
                grid.addWidget(value, i, j)
            self.region_labels.append(values)
        layout.addLayout(grid)
        layout.addStretch()
        actions = QHBoxLayout()
        self.calibrate_button = button("校准整卡区域", "accent")
        self.calibrate_button.clicked.connect(lambda: self.controller.calibrate_requested.emit())
        self.reset_button = button("恢复默认区域")
        self.reset_button.clicked.connect(self.controller.reset_regions)
        self.calibrate_titles_button = button("校准自动扫卡标题")
        self.calibrate_titles_button.clicked.connect(self.title_calibration_requested.emit)
        self.test_image_button = button("导入测试图识别")
        self.test_image_button.clicked.connect(self._test_image)
        self.controller.ocr_busy_changed.connect(self._ocr_busy)
        self._ocr_busy()
        actions.addWidget(self.calibrate_button)
        actions.addWidget(self.calibrate_titles_button)
        actions.addWidget(self.reset_button)
        layout.addLayout(actions)
        layout.addWidget(self.test_image_button)
        return frame

    def _ocr_busy(self):
        for control in (self.calibrate_button, self.calibrate_titles_button, self.test_image_button):
            control.setEnabled(not self.controller.ocr_busy)

    def _test_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "识别海克斯截图", "", "截图 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.controller.request_ocr(path)

    def refresh_settings(self):
        settings = self.controller.settings
        # 调整浮窗透明度时保留尚未提交的热键输入。
        keys = (settings.ocr_hotkey, settings.overlay_hotkey, settings.hide_hotkey)
        if self._shown_keys != keys:
            displaced = self._shown_keys and self.peek_hotkey.currentData() and not settings.peek_hotkey
            self._hud_hint("全局热键已占用原按键，请重新选择按住看出装的键位。" if displaced else "")
            self._shown_keys = keys
            self.ocr_hotkey.setText(keys[0])
            self.overlay_hotkey.setText(keys[1])
            self.hide_hotkey.setText(keys[2])
            self._hotkey_hint(self.controller.hotkey_error)
        for key, widget in self.hud_controls.items():
            value = getattr(settings, key)
            with QSignalBlocker(widget):
                if isinstance(widget, QCheckBox):
                    widget.setChecked(value)
                else:
                    widget.setCurrentIndex(widget.findData(value))
        self.overlay_button.setText(f"迷你浮窗  ·  {settings.overlay_hotkey}")
        self.corner_position.setEnabled(settings.corner_trigger_enabled)
        self.hud_label_position.setEnabled(settings.hud_overlay_enabled)
        for key, check in self.visibility_checks.items():
            with QSignalBlocker(check):
                check.setChecked(getattr(settings, key))
        with QSignalBlocker(self.close_action_combo):
            self.close_action_combo.setCurrentIndex(self.close_action_combo.findData(settings.close_action))
        with QSignalBlocker(self.opacity), QSignalBlocker(self.auto_ocr):
            self.opacity.setValue(round(settings.overlay_opacity * 100))
            self.auto_ocr.setChecked(settings.auto_ocr)
        self.opacity_value.setText(f"{self.opacity.value()}%")
        with (QSignalBlocker(self.auto_sync_data), QSignalBlocker(self.sync_interval),
              QSignalBlocker(self.data_mirror), QSignalBlocker(self.auto_check_app_update),
              QSignalBlocker(self.update_interval)):
            self.auto_sync_data.setChecked(settings.auto_sync_data)
            self.sync_interval.setValue(settings.auto_sync_interval_hours)
            self.sync_interval.setEnabled(settings.auto_sync_data)
            self.data_mirror.setCurrentIndex(self.data_mirror.findData(settings.data_mirror))
            self.custom_data_base_url.setVisible(settings.data_mirror == "custom")
            self.auto_check_app_update.setChecked(settings.auto_check_app_update)
            self.update_interval.setValue(settings.app_update_check_minutes)
        for edit, text in ((self.custom_data_base_url, settings.custom_data_base_url),
                           (self.update_source, settings.update_source)):
            if not edit.isModified() and edit.text() != text:
                edit.setText(text)
        self._update_busy()
        self.last_sync.setText("上次同步  " + (_local_time(settings.last_data_sync_at) or "尚未同步"))
        for row, region in zip(self.region_labels, settings.ocr_regions):
            for field, value in zip(row, region):
                field.setText(f"{value:.1%}")

    def _sync_options(self):
        frame = card()
        layout = _column(frame)
        layout.addWidget(label("自动同步与数据加速", 15, GOLD, True))
        row = QHBoxLayout()
        self.auto_sync_data = QCheckBox("启动时自动同步")
        row.addWidget(self.auto_sync_data)
        row.addStretch()
        row.addWidget(label("间隔", 13, MUTED))
        self.sync_interval = QSpinBox()
        self.sync_interval.setRange(1, 168)
        self.sync_interval.setSuffix(" 小时")
        self.sync_interval.setKeyboardTracking(False)
        row.addWidget(self.sync_interval)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(label("数据下载源", 13, MUTED))
        self.data_mirror = QComboBox()
        for key, name in (("auto", "自动回退"), ("github", "GitHub 直连"),
                          ("jsdelivr", "jsDelivr 加速"), ("fastly", "Fastly 加速"),
                          ("custom", "自定义地址")):
            self.data_mirror.addItem(name, key)
        row.addWidget(self.data_mirror, 1)
        layout.addLayout(row)
        self.custom_data_base_url = QLineEdit()
        self.custom_data_base_url.setPlaceholderText("https://镜像地址/aramhex-data")
        self.custom_data_base_url.setMaxLength(2048)
        layout.addWidget(self.custom_data_base_url)
        self.mirror_hint = label("", 12, MUTED, wrap=True)
        layout.addWidget(self.mirror_hint)
        layout.addStretch()
        self.last_sync = label("", 13, CYAN)
        layout.addWidget(self.last_sync)
        self.auto_sync_data.toggled.connect(self._save_sync)
        self.sync_interval.valueChanged.connect(self._save_sync)
        self.data_mirror.currentIndexChanged.connect(self._save_sync)
        self.custom_data_base_url.editingFinished.connect(self._save_sync)
        self._mirror_hint(self.controller.settings.data_mirror)
        return frame

    def _mirror_hint(self, mirror, invalid=False):
        if invalid:
            text = "地址无效，已清空。请填写 HTTPS 或本机 HTTP 地址。"
        elif mirror == "custom":
            text = "填写包含 latest.json 的目录地址，仅使用可信镜像。"
        elif mirror == "auto":
            text = "依次尝试 GitHub、jsDelivr 和 Fastly，自动切换可用源。"
        else:
            text = "下载后校验统计文件。网络不稳定时可切回自动回退。"
        self.mirror_hint.setText(text)

    def _save_sync(self):
        mirror = self.data_mirror.currentData()
        url = self.custom_data_base_url.text().strip()
        self.custom_data_base_url.setModified(False)
        self.controller.set_sync_preferences(self.auto_sync_data.isChecked(), self.sync_interval.value(),
                                             mirror, url)
        self._mirror_hint(mirror, bool(url and not self.controller.settings.custom_data_base_url))

    def _update_options(self):
        frame = card()
        layout = _column(frame)
        row = QHBoxLayout()
        row.addWidget(label("程序更新与分享", 15, GOLD, True))
        row.addStretch()
        row.addWidget(label("绿色便携版" if FROZEN else "源码运行版", 12, MUTED))
        row.addWidget(badge(f"v{APP_VERSION}", CYAN))
        layout.addLayout(row)
        row = QHBoxLayout()
        self.auto_check_app_update = QCheckBox("自动检查更新")
        self.auto_check_app_update.setToolTip("启动后及后台运行时定期检查，局内发现新版会在对局结束后提示。")
        row.addWidget(self.auto_check_app_update)
        row.addStretch()
        row.addWidget(label("间隔", 13, MUTED))
        self.update_interval = QSpinBox()
        self.update_interval.setRange(*UPDATE_CHECK_MINUTES_RANGE)
        self.update_interval.setSuffix(" 分钟")
        self.update_interval.setAccessibleName("程序更新检查间隔")
        self.update_interval.setKeyboardTracking(False)
        row.addWidget(self.update_interval)
        layout.addLayout(row)
        layout.addWidget(label("更新发布源  ·  仅填写可信来源，清空即关闭检查", 12, MUTED, wrap=True))
        row = QHBoxLayout()
        self.update_source = QLineEdit()
        self.update_source.setMaxLength(2048)
        self.update_source.setAccessibleName("更新发布源")
        self.update_source.setClearButtonEnabled(True)
        self.update_source.setPlaceholderText("已关闭，填写仓库名或清单地址")
        self.update_source.setToolTip("也支持 GitHub / Gitee 的 Release API 或 HTTPS 更新清单地址")
        row.addWidget(self.update_source, 1)
        self.reset_update_source = button("恢复默认")
        self.reset_update_source.setToolTip(f"使用默认发布源 {DEFAULT_UPDATE_SOURCE}")
        row.addWidget(self.reset_update_source)
        layout.addLayout(row)
        layout.addStretch()
        row = QHBoxLayout()
        self.update_status = label("", 12, MUTED, wrap=True)
        row.addWidget(self.update_status, 1)
        self.local_update_button = button("本地包更新")
        self.local_update_button.setToolTip("选择可信的绿色版 ZIP，校验通过后自动更新并重启。")
        row.addWidget(self.local_update_button)
        self.check_update_button = button("检查程序更新", "accent")
        row.addWidget(self.check_update_button)
        layout.addLayout(row)
        self.auto_check_app_update.toggled.connect(self._save_update)
        self.update_interval.valueChanged.connect(self._save_update)
        self.update_source.editingFinished.connect(self._save_update)
        self.reset_update_source.clicked.connect(self._reset_update_source)
        self.local_update_button.clicked.connect(self._local_update)
        self.check_update_button.clicked.connect(self._check_update)
        return frame

    def _reset_update_source(self):
        self.update_source.setText(DEFAULT_UPDATE_SOURCE)
        self._save_update()

    def _local_update(self):
        if not FROZEN:
            self.controller.notice.emit("本地包更新仅适用于绿色便携版，源码运行版请手动更新。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择可信的绿色版更新包，校验通过后将自动安装并重启", "", "绿色版更新包 (*.zip)")
        if path:
            self.controller.install_local_update(Path(path), confirm_unverified=self._confirm_unverified)

    def _confirm_unverified(self, path):
        box = QMessageBox(QMessageBox.Warning, "本地更新缺少 SHA-256 校验文件",
                          "未附带校验文件，仅限可信来源", parent=self)
        box.setTextFormat(Qt.PlainText)
        box.setInformativeText(f"无法核对发布者提供的摘要。安装会替换程序并重启。\n\n{path}")
        proceed = box.addButton("我信任此来源，继续安装", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is proceed

    def _save_update(self):
        source = self.update_source.text().strip()
        if source and not normalize_update_source(source):
            self.update_status.setText("发布源无效，未保存。请检查仓库名或 HTTPS 地址。")
            with QSignalBlocker(self.auto_check_app_update), QSignalBlocker(self.update_interval):
                self.auto_check_app_update.setChecked(self.controller.settings.auto_check_app_update)
                self.update_interval.setValue(self.controller.settings.app_update_check_minutes)
            return False
        self.update_source.setModified(False)
        enabled = self.auto_check_app_update.isChecked()
        minutes = self.update_interval.value()
        s = self.controller.settings
        if (s.auto_check_app_update, s.update_source, s.app_update_check_minutes) != (enabled, source, minutes):
            self.controller.set_update_preferences(enabled, source, minutes)
        self._update_status(self.controller.update_status)
        return True

    def _check_update(self):
        if self._save_update():
            self.controller.check_app_update()

    def _update_busy(self):
        ready = not self.controller.update_busy
        self.check_update_button.setEnabled(ready and not self.controller.offline)
        self.local_update_button.setEnabled(ready)
        self.update_source.setEnabled(ready)
        self.reset_update_source.setEnabled(ready)
        self.auto_check_app_update.setEnabled(ready)
        self.update_interval.setEnabled(ready and self.auto_check_app_update.isChecked())

    def _update_status(self, text):
        if not text:
            if self.controller.offline:
                text = "离线模式，已暂停联网检查"
            else:
                text = "已配置发布源" if self.controller.settings.update_source else "已关闭联网检查"
        # 网络异常可能包含大段网址或底层错误，保留完整悬停提示。
        brief = " ".join(text.split())
        self.update_status.setText(_feedback(brief if len(brief) <= 26 else brief[:24] + "…"))
        self.update_status.setToolTip(text)

    def _data(self):
        frame = card()
        layout = _column(frame)
        header = QHBoxLayout()
        header.addWidget(label("统计数据", 15, GOLD, True))
        self.cache_state = label("", 12, CYAN, True)
        header.addStretch()
        header.addWidget(self.cache_state)
        layout.addLayout(header)
        grid = QGridLayout()
        grid.setVerticalSpacing(3)
        self.values = []
        for i, name in enumerate(("当前版本", "模式", "样本场次", "数据时间", "当前分段英雄统计")):
            grid.addWidget(label(name, 12, MUTED), i, 0)
            field = label("", 13, TEXT, True)
            self.values.append(field)
            grid.addWidget(field, i, 1, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(grid)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.setSpacing(5)
        self.sync_button = button("立即同步", "primary")
        self.sync_button.clicked.connect(self.controller.sync_data)
        self.export_button = button("导出离线包")
        self.export_button.setToolTip("导出已同步或导入的完整缓存，内置离线样本不参与导出。")
        self.export_button.clicked.connect(self._export_bundle)
        self.import_button = button("导入离线包")
        self.import_button.clicked.connect(self._import_bundle)
        for btn in (self.sync_button, self.export_button, self.import_button):
            actions.addWidget(btn)
        layout.addLayout(actions)
        return frame

    def _busy_changed(self):
        ready = not self.controller.sync_busy
        self.sync_button.setEnabled(ready and not self.controller.offline)
        if self.controller.offline:
            self.sync_button.setToolTip("离线模式已禁用联网同步，可导入本机数据包。")
        self.export_button.setEnabled(ready)
        self.import_button.setEnabled(ready)

    def refresh_data(self):
        repo = self.controller.repo
        meta = repo.meta
        state = "离线兜底样本" if repo.using_fallback else "完整缓存"
        self.cache_state.setText(state + ("  ·  离线模式" if self.controller.offline else ""))
        timestamp = _local_time(meta.snapshot_at) or str(meta.snapshot_at)
        values = (
            meta.patch, "常规大乱斗" if meta.mode == "normal" else meta.mode, f"{meta.matches:,}",
            timestamp, f"{len(repo.list_heroes())} / {len(repo.list_champions())}",
        )
        for field, value in zip(self.values, values):
            field.setText(str(value))
        self._busy_changed()

    def _export_bundle(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出离线包", "海克斯统计.json", "离线数据包 (*.json)")
        if path:
            self.controller.export_bundle(Path(path))

    def _import_bundle(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入可信来源的离线包", "", "离线数据包 (*.json)")
        if path:
            self.controller.import_bundle(Path(path))

    @staticmethod
    def _source():
        frame = card(highlight=True)
        layout = _column(frame)
        row = QHBoxLayout()
        row.addWidget(label("数据来源", 15, GOLD, True))
        source = label("", 13, TEXT, True)
        source.setTextFormat(Qt.RichText)
        source.setOpenExternalLinks(True)
        source.setText(f'<a href="{ARAMHEX_SOURCE}" style="color:{CYAN}">AramHex 统计数据 ↗</a>')
        row.addWidget(source)
        row.addStretch()
        license_link = badge("", AMBER)
        license_link.setTextFormat(Qt.RichText)
        license_link.setOpenExternalLinks(True)
        license_link.setText(f'<a href="{ARAMHEX_LICENSE_URL}" style="color:{AMBER}">'
                             f'{ARAMHEX_LICENSE} 协议 ↗</a>')
        row.addWidget(license_link)
        layout.addLayout(row)
        layout.addWidget(label(
            "本助手是非官方社区项目，未经 Riot Games 认可或赞助，仅限个人学习与非商用。"
            "胜率反映历史样本中的相关性，不能证明因果关系，也不保证本局结果。",
            12, TEXT, wrap=True,
        ))
        layout.addWidget(label(
            "只读监控  ·  通过本机 LCU 和 Live Client 接口获取对局状态，截图仅在本机识别。"
            "不注入游戏、不读取进程内存、不代替玩家操作。",
            12, MUTED, wrap=True,
        ))
        return frame


class SettingsDialog(QDialog):
    """独立的非模态面板，允许预览过程中实时切换 HUD 选项。"""

    def sizeHint(self):
        return QSize(520, 600).grownBy(self.contentsMargins())

    def __init__(self, controller, parent=None):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint)
        self.setProperty("frameless", True)
        shell = window_shell(self)
        self.setWindowTitle("海克斯助手 · 设置")
        self.resize(self.sizeHint().boundedTo(self.screen().availableGeometry().size()))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(shell)
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(14, 0, 14, 12)
        layout.setSpacing(0)
        self.bar = TitleBar()
        self.bar.setFixedHeight(46)
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(emblem(22))
        row.addWidget(label("设置", 16, TEXT, True))
        row.addStretch()
        self.close_button = button("×")
        self.close_button.setAccessibleName("关闭设置")
        self.close_button.setObjectName("close")
        self.close_button.setFixedSize(26, 26)
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.close_button)
        layout.addWidget(self.bar)
        self.view = SettingsView(controller)
        layout.addWidget(self.view, 1)
        for control in self.findChildren(QPushButton):
            control.setAutoDefault(False)
