"""热键、对局显隐、托盘、识别区域与本地数据管理。"""

import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLineEdit, QSlider,
    QSpinBox, QVBoxLayout, QWidget,
)

from ...config import (
    APP_VERSION, ARAMHEX_LICENSE, ARAMHEX_LICENSE_URL, ARAMHEX_SOURCE, DEFAULT_OCR_REGIONS,
    DEFAULT_UPDATE_SOURCE, FROZEN, UPDATE_CHECK_MINUTES_RANGE, normalize_update_source,
)
from ..theme import AMBER, CYAN, GOLD, MUTED, TEXT, badge, button, card, label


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
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        header = QHBoxLayout()
        header.addWidget(label("设置与数据", 19, TEXT, True))
        header.addStretch()
        header.addWidget(label("有效设置自动保存到本机", 13, MUTED))
        self.quit_button = button("退出程序", "danger")
        self.quit_button.clicked.connect(lambda: controller.quit_requested.emit())
        header.addWidget(self.quit_button)
        layout.addLayout(header)
        for left, right in ((self._sync_options(), self._update_options()),
                            (self._preferences(), self._visibility()),
                            (self._ocr(), self._data())):
            row = QHBoxLayout()
            row.setSpacing(9)
            row.addWidget(left, 1)
            row.addWidget(right, 1)
            layout.addLayout(row)
        layout.addWidget(self._source())
        layout.addStretch()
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

    def _preferences(self):
        frame = card()
        layout = _column(frame)
        layout.addWidget(label("全局热键与浮窗", 15, GOLD, True))
        inputs = QGridLayout()
        inputs.setHorizontalSpacing(9)
        inputs.setVerticalSpacing(3)
        inputs.setColumnStretch(1, 1)
        self._shown_keys = None
        self.ocr_hotkey = QLineEdit()
        self.overlay_hotkey = QLineEdit()
        self.hide_hotkey = QLineEdit()
        for i, (name, edit) in enumerate((("截图识别", self.ocr_hotkey), ("切换浮窗", self.overlay_hotkey),
                                         ("一键隐藏", self.hide_hotkey))):
            inputs.addWidget(label(name, 13, MUTED), i, 0)
            inputs.addWidget(edit, i, 1)
            edit.setMaxLength(48)
            edit.setAccessibleName(name)
            edit.textChanged.connect(edit.setToolTip)
            edit.editingFinished.connect(self._apply_hotkeys)
        layout.addLayout(inputs)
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
        self.visibility_checks = {}
        for key, title in (
            ("hide_main_on_game_start", "进游戏自动隐藏主窗口"),
            ("show_overlay_on_game_start", "进游戏自动显示迷你浮窗"),
            ("restore_main_on_game_end", "对局结束自动恢复主窗口"),
            ("close_to_tray", "关闭主窗口时隐藏到系统托盘"),
        ):
            check = QCheckBox(title)
            check.toggled.connect(lambda enabled, name=key: self.controller.set_visibility_preference(name, enabled))
            layout.addWidget(check, 0, Qt.AlignmentFlag.AlignLeft)
            self.visibility_checks[key] = check
            setattr(self, key, check)
        layout.addStretch()
        layout.addWidget(label("双击托盘图标可切换主窗口。再次按一键隐藏热键可恢复窗口，局内优先显示浮窗。",
                               12, MUTED, wrap=True))
        return frame

    def _ocr(self):
        frame = card()
        layout = _column(frame)
        row = QHBoxLayout()
        row.addWidget(label("海克斯识别", 15, GOLD, True))
        row.addStretch()
        self.auto_ocr = QCheckBox("局内自动 OCR")
        self.auto_ocr.toggled.connect(self.controller.set_auto_ocr)
        row.addWidget(self.auto_ocr)
        layout.addLayout(row)
        layout.addWidget(label("识别区域占屏幕宽高的比例", 12, MUTED))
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
        self.calibrate_button = button("校准识别区域", "accent")
        self.calibrate_button.clicked.connect(lambda: self.controller.calibrate_requested.emit())
        self.reset_button = button("恢复默认区域")
        self.reset_button.clicked.connect(lambda: self.controller.set_regions(list(DEFAULT_OCR_REGIONS)))
        actions.addWidget(self.calibrate_button)
        actions.addWidget(self.reset_button)
        layout.addLayout(actions)
        return frame

    def refresh_settings(self):
        settings = self.controller.settings
        # 调整浮窗透明度时保留尚未提交的热键输入。
        keys = (settings.ocr_hotkey, settings.overlay_hotkey, settings.hide_hotkey)
        if self._shown_keys != keys:
            self._shown_keys = keys
            self.ocr_hotkey.setText(keys[0])
            self.overlay_hotkey.setText(keys[1])
            self.hide_hotkey.setText(keys[2])
            self._hotkey_hint(self.controller.hotkey_error)
        for key, check in self.visibility_checks.items():
            with QSignalBlocker(check):
                check.setChecked(getattr(settings, key))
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
            self.controller.install_local_update(Path(path))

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
        source = label(ARAMHEX_SOURCE.removeprefix("https://"), 13, TEXT, True)
        source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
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
