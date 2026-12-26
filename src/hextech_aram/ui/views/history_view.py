"""个人战绩、手动补录与按英雄、海克斯汇总。"""

from datetime import datetime
from html import escape
from sqlite3 import Error as DatabaseError
from uuid import uuid4

from PySide6.QtCore import QDateTime, QRect, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QComboBox, QDateTimeEdit, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QSpinBox, QStackedWidget,
    QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ...models import LivePlayerState, PersonalMatchRecord
from ...storage.match_store import local_played_at
from ..theme import AMBER, CYAN, GOLD, MUTED, PURPLE, RARITY_COLORS, RED, TEXT, button, card, label, segments
from .icon_delegate import CARD_LIST_STYLE, IconDelegate


def _format_played_at(played_at: datetime) -> str:
    """旧库可能已有无法转为本机时间的对局，仍允许查看和删除。"""
    try:
        return local_played_at(played_at).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return played_at.isoformat()


def _hero_name(repo, hid):
    if hero := repo.get_hero(hid):
        return hero.name
    # Data Dragon 的英雄名在 title 字段，统计表的同名字段则是称号。
    info = repo.get_champion(hid)
    return (info.title or info.name) if info else f"英雄 {hid}"


def _augment_name(repo, aid):
    meta = repo.get_augment(aid)
    return meta.name if meta else f"海克斯 {aid}"


def _searchable_combo():
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
    combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    return combo


class MatchDialog(QDialog):
    """编辑只修改海克斯和备注，保留结算时记录的玩家快照。"""

    def __init__(self, controller, record=None, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.controller = controller
        self.record = record
        self.setWindowTitle("编辑对局" if record else "手动补录对局")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)
        layout.addWidget(label(self.windowTitle(), 17, GOLD, True))
        if record:
            name = _hero_name(controller.repo, record.player.hero_id)
            layout.addWidget(label(f"{name}    ·    {_format_played_at(record.played_at)}", 14, MUTED))
        else:
            self._manual_fields(layout)

        row = QHBoxLayout()
        self.augment = _searchable_combo()
        for aug in sorted(controller.repo.get_all_augments(), key=lambda a: a.name):
            self.augment.addItem(aug.name, aug.augment_id)
        self.augment.setCurrentIndex(-1)
        self.augment.lineEdit().setPlaceholderText("输入海克斯名称或从列表选择")
        self.add_augment_button = button("添加")
        self.add_augment_button.clicked.connect(self.add_augment)
        remove = button("移除")
        remove.clicked.connect(self._remove_augment)
        row.addWidget(self.augment, 1)
        row.addWidget(self.add_augment_button)
        row.addWidget(remove)
        layout.addLayout(row)
        self.augments = QListWidget()
        self.augments.setFixedHeight(86)
        if record:
            for aid in record.player.augment_ids:
                self._append_augment(aid)
        layout.addWidget(self.augments)
        self.notes = QPlainTextEdit(placeholderText="对局备注（选填）")
        self.notes.setFixedHeight(56)
        if record:
            self.notes.setPlainText(record.notes)
        layout.addWidget(self.notes)
        self.error = label("", 13, AMBER, wrap=True)
        self.error.hide()
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        if record:
            self.delete_button = button("删除对局", "danger")
            self.delete_button.setAutoDefault(False)
            self.delete_button.clicked.connect(self._delete)
            actions.addWidget(self.delete_button)
        actions.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        self.save_button = button("保存", "primary")
        self.save_button.clicked.connect(self.save)
        actions.addWidget(cancel)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)

    def _manual_fields(self, layout):
        fields = QFormLayout()
        self.hero = _searchable_combo()
        repo = self.controller.repo
        for hid, info in sorted(repo.list_champions().items(), key=lambda pair: pair[1].en_key):
            self.hero.addItem(f"{info.title} · {info.name}   {info.en_key}", hid)
        self.hero.setCurrentIndex(max(0, self.hero.findData(self.controller.hero_id)))
        fields.addRow("对局英雄", self.hero)
        self.time = QDateTimeEdit(QDateTime.currentDateTime())
        self.time.setCalendarPopup(True)
        self.time.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.result = QComboBox()
        self.result.addItems(("胜利", "失败"))
        row = QHBoxLayout()
        row.addWidget(self.time, 1)
        row.addWidget(self.result)
        fields.addRow("对局时间", row)
        self.kills, self.deaths, self.assists = QSpinBox(), QSpinBox(), QSpinBox()
        score = QHBoxLayout()
        for field, suffix in zip((self.kills, self.deaths, self.assists), (" 击杀", " 死亡", " 助攻")):
            field.setRange(0, 999)
            field.setSuffix(suffix)
            score.addWidget(field)
        fields.addRow("个人表现", score)
        self.minutes, self.seconds = QSpinBox(), QSpinBox()
        self.minutes.setRange(0, 999)
        self.minutes.setSuffix(" 分")
        self.seconds.setRange(0, 59)
        self.seconds.setSuffix(" 秒")
        duration = QHBoxLayout()
        duration.addWidget(self.minutes)
        duration.addWidget(self.seconds)
        fields.addRow("游戏时长", duration)
        layout.addLayout(fields)

    def _append_augment(self, aid):
        item = QListWidgetItem(_augment_name(self.controller.repo, aid), self.augments)
        item.setData(Qt.ItemDataRole.UserRole, aid)
        self.augments.setCurrentItem(item)

    def _remove_augment(self):
        if self.augments.currentRow() >= 0:
            self.augments.takeItem(self.augments.currentRow())

    def _ids(self):
        return tuple(self.augments.item(i).data(Qt.ItemDataRole.UserRole)
                     for i in range(self.augments.count()))

    def _show_error(self, message):
        self.error.setText(message)
        self.error.show()

    def add_augment(self):
        index = self.augment.findText(self.augment.currentText().strip())
        if index < 0:
            self._show_error("请从下拉列表中选择海克斯。")
            return False
        aid = self.augment.itemData(index)
        if aid not in self._ids():
            self._append_augment(aid)
        self.augment.setCurrentIndex(-1)
        self.augment.clearEditText()
        self.error.hide()
        return True

    def save(self):
        if self.augment.currentText().strip() and not self.add_augment():
            return
        store = self.controller.store
        notes = self.notes.toPlainText()
        try:
            if self.record:
                if not store.update_match_augments(self.record.match_id, self._ids(), notes):
                    self._show_error("该对局已被删除。")
                    return
            else:
                index = self.hero.findText(self.hero.currentText().strip())
                if index < 0:
                    self._show_error("请从下拉列表中选择英雄。")
                    return
                player = LivePlayerState(
                    self.hero.itemData(index), kills=self.kills.value(), deaths=self.deaths.value(),
                    assists=self.assists.value(), augment_ids=self._ids(),
                )
                store.upsert_match(PersonalMatchRecord(
                    match_id=f"manual-{uuid4().hex}",
                    played_at=self.time.dateTime().toPython().astimezone(),
                    patch=self.controller.repo.meta.patch, player=player,
                    won=self.result.currentIndex() == 0, band=self.controller.repo.band,
                    duration_seconds=self.minutes.value() * 60 + self.seconds.value(), notes=notes,
                ))
        except (DatabaseError, OSError, ValueError, OverflowError) as exc:
            self._show_error(f"保存失败，{exc}")
            return
        self.controller.history_changed.emit()
        self.accept()

    def _delete(self):
        match = self.record
        hero = _hero_name(self.controller.repo, match.player.hero_id)
        box = QMessageBox(self)
        box.setWindowTitle("删除对局")
        box.setText(f"删除 {_format_played_at(match.played_at)} 的{hero}对局？")
        box.setInformativeText("删除后无法恢复，个人统计将同步更新。")
        confirm = box.addButton("确认删除", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton("取消", QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is confirm:
            try:
                self.controller.store.delete_match(match.match_id)
            except DatabaseError as exc:
                self._show_error(f"删除失败，{exc}")
                return
            self.controller.history_changed.emit()
            self.accept()


class _MatchDelegate(IconDelegate):
    """只绘制屏幕内的战绩，完整对局信息保存在行的文本和提示中。"""

    def paint(self, painter, option, index):
        record = index.data(Qt.UserRole)
        repo, player = self.controller.repo, record.player
        name = _hero_name(repo, player.hero_id)
        color = "#56DEAE" if record.won else RED
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(option.rect.topLeft())
        width = option.rect.width()
        right = width - 10
        active = option.state & (QStyle.State_MouseOver | QStyle.State_Selected)
        painter.setBrush(QColor("#183149" if active else "#102039"))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(0, 2, width, 72, 10, 10)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(1, 10, 3, 56, 1, 1)
        font = option.font
        font.setBold(True)
        font.setPixelSize(12)
        painter.setFont(font)
        self.draw_icon(painter, QRect(12, 10, 38, 38), "hero", player.hero_id, name, color)
        painter.setPen(QColor(color))
        painter.drawText(QRect(12, 49, 38, 20), Qt.AlignCenter, "胜利" if record.won else "失败")
        minutes, seconds = divmod(record.duration_seconds, 60)
        duration = f"{minutes:02d}:{seconds:02d}"
        score = f"{player.kills} / {player.deaths} / {player.assists}"
        right_align = Qt.AlignVCenter | Qt.AlignRight
        left_align = Qt.AlignVCenter | Qt.AlignLeft
        painter.setPen(QColor(MUTED))
        painter.drawText(QRect(right - 48, 8, 48, 19), right_align, duration)
        painter.setPen(QColor(TEXT))
        font.setPixelSize(13)
        painter.setFont(font)
        score_width = painter.fontMetrics().horizontalAdvance(score) + 2
        painter.drawText(QRect(right - 55 - score_width, 8, score_width, 19), right_align, score)
        available = right - 55 - score_width - 64
        painter.drawText(QRect(60, 8, available, 19), left_align,
                         painter.fontMetrics().elidedText(name, Qt.ElideRight, available))

        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        x = 60
        for i, aid in enumerate(player.augment_ids):
            meta = repo.get_augment(aid)
            tint = RARITY_COLORS[meta.rarity] if meta else MUTED
            text = _augment_name(repo, aid)
            chip = painter.fontMetrics().horizontalAdvance(text) + 12
            remaining = len(player.augment_ids) - i
            if x + chip + (32 if remaining > 1 else 0) > right:
                painter.setPen(QColor(MUTED))
                painter.drawText(QRect(x, 30, right - x, 18), left_align, f"+{remaining}")
                break
            fill = QColor(tint)
            fill.setAlpha(30)
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            rect = QRect(x, 30, chip, 18)
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(QColor(tint))
            painter.drawText(rect, Qt.AlignCenter, text)
            x += chip + 5
        painter.setPen(QColor(MUTED))
        if not player.augment_ids:
            painter.drawText(QRect(60, 30, right - 60, 18), left_align, "点击补录海克斯")
        caption = _format_played_at(record.played_at)
        if record.notes:
            caption += "   ·   " + " ".join(record.notes.split())
        painter.drawText(QRect(60, 51, right - 60, 17), left_align,
                         painter.fontMetrics().elidedText(caption, Qt.ElideRight, right - 60))
        painter.restore()


class _Table(QTableWidget):
    def __init__(self, headers):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QTableWidget.SingleSelection)
        self.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(36)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        if len(headers) == 1:
            self.setStyleSheet(CARD_LIST_STYLE)
            header.hide()
            self.verticalHeader().setDefaultSectionSize(76)
        else:
            self.setStyleSheet("QTableWidget { background:transparent; border:none; font-size:12px; }"
                               "QHeaderView::section { font-size:12px; background:#102139; }")
            self.setAlternatingRowColors(True)
            self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            for col, width in enumerate((48, 48, 66, 60)[:len(headers) - 1], 1):
                self.setColumnWidth(col, width)
        self.empty = label("", 13, MUTED, wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        QVBoxLayout(self.viewport()).addWidget(self.empty)

    def prepare(self, size, empty_text):
        self.setRowCount(size)
        self.empty.setVisible(not size)
        self.empty.setText(empty_text)

    def put_row(self, row, values, colors):
        for column, text in enumerate(values):
            cell = QTableWidgetItem(text)
            cell.setTextAlignment(Qt.AlignCenter)
            if column in colors:
                cell.setForeground(QColor(colors[column]))
            cell.setToolTip(f"<qt>{escape(text)}</qt>")
            self.setItem(row, column, cell)


class HistoryView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        stats = QHBoxLayout()
        stats.setSpacing(6)
        self.kpis = {}
        for key, title, color in (
            ("games", "总场次", GOLD), ("win_rate", "总胜率", CYAN), ("recent_win_rate", "近 20 场胜率", PURPLE),
        ):
            panel = card()
            column = QVBoxLayout(panel)
            column.setContentsMargins(4, 6, 4, 6)
            column.setSpacing(1)
            column.addWidget(label(title, 11, MUTED), 0, Qt.AlignCenter)
            self.kpis[key] = label("", 18, color, True)
            column.addWidget(self.kpis[key], 0, Qt.AlignCenter)
            stats.addWidget(panel, 1)
        layout.addLayout(stats)
        bar = QHBoxLayout()
        switch, self.tab_group = segments(("对局", "英雄", "海克斯"))
        self.tabs = QStackedWidget()
        self.tab_group.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda i: self.tab_group.button(i).setChecked(True))
        bar.addWidget(switch, 1)
        self.actions_button = button("操作")
        self.actions_button.setFixedWidth(72)
        self.menu = QMenu(self.actions_button)
        self.add_action = self.menu.addAction("手动补录", self._add)
        self.demo_action = self.menu.addAction("写入模拟战绩", controller.save_demo_record)
        self.menu.addSeparator()
        self.menu.addAction("导入 JSON", self._import_json)
        self.menu.addAction("导出 JSON", self._export_json)
        self.actions_button.setMenu(self.menu)
        bar.addWidget(self.actions_button)
        layout.addLayout(bar)
        layout.addWidget(self.tabs, 1)
        detail = QWidget()
        body = QVBoxLayout(detail)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        filters = QHBoxLayout()
        self.hero_filter, self.result_filter = QComboBox(), QComboBox()
        self.hero_filter.setMinimumWidth(120)
        for title, data in (("全部结果", None), ("胜利", True), ("失败", False)):
            self.result_filter.addItem(title, data)
        for combo in (self.hero_filter, self.result_filter):
            combo.currentIndexChanged.connect(self._refresh_matches)
            filters.addWidget(combo)
        self.count = label("", 12, MUTED)
        filters.addStretch()
        filters.addWidget(self.count)
        body.addLayout(filters)
        self.table = _Table(("对局",))
        self.table.setItemDelegate(_MatchDelegate(controller, self.table))
        self.table.setMouseTracking(True)
        self.table.setCursor(Qt.PointingHandCursor)
        self.table.cellClicked.connect(self._edit)
        self.table.cellActivated.connect(self._edit)
        body.addWidget(self.table)
        self.tabs.addWidget(detail)
        self.hero_table = _Table(("英雄", "场次", "胜场", "胜率", "KDA"))
        self.augment_table = _Table(("海克斯", "场次", "胜场", "胜率"))
        self.tabs.addWidget(self.hero_table)
        self.tabs.addWidget(self.augment_table)
        self._mode_changed()
        if controller.store is None:
            self.setEnabled(False)
            for field in self.kpis.values():
                field.setText("—")
            self.table.prepare(0, "战绩库无法打开，个人战绩功能已停用。\n请先备份原库，再使用有效备份恢复并重启。")
            return
        controller.history_changed.connect(self.refresh)
        controller.data_changed.connect(self.refresh)
        controller.mode_changed.connect(self._mode_changed)
        self.refresh()

    def _mode_changed(self):
        self.demo_action.setVisible(self.controller.demo)

    def refresh(self):
        store, repo = self.controller.store, self.controller.repo
        overview = store.get_overview_stats()
        for key, field in self.kpis.items():
            field.setText(format(overview[key], ",d" if key == "games" else ".2%"))
        self.kpis["games"].setToolTip(f"平均 KDA  {overview['avg_kda']:.2f}")
        heroes = store.get_hero_stats()
        with QSignalBlocker(self.hero_filter):
            selected = self.hero_filter.currentData()
            self.hero_filter.clear()
            self.hero_filter.addItem("全部英雄", None)
            for stat in heroes:
                hid = stat["hero_id"]
                self.hero_filter.addItem(_hero_name(repo, hid), hid)
            self.hero_filter.setCurrentIndex(max(0, self.hero_filter.findData(selected)))
        for table, rows in ((self.hero_table, heroes), (self.augment_table, store.get_augment_stats())):
            table.prepare(len(rows), f"暂无{table.horizontalHeaderItem(0).text()}统计，记录对局后将在此汇总。")
            for i, stat in enumerate(rows):
                name = (_hero_name(repo, stat["hero_id"]) if "hero_id" in stat
                        else _augment_name(repo, stat["augment_id"]))
                cells = [name, str(stat["games"]), str(stat["wins"]), f"{stat['win_rate']:.2%}"]
                if "avg_kda" in stat:
                    cells.append(f"{stat['avg_kda']:.2f}")
                table.put_row(i, cells, {0: GOLD, 3: CYAN if stat["win_rate"] >= 0.5 else AMBER})
        self._refresh_matches()

    def _refresh_matches(self):
        repo = self.controller.repo
        self.records = self.controller.store.list_matches(
            limit=None, hero_id=self.hero_filter.currentData(), won=self.result_filter.currentData()
        )
        self.table.clearSelection()
        filtered = self.hero_filter.currentIndex() > 0 or self.result_filter.currentIndex() > 0
        self.table.prepare(len(self.records), "没有符合筛选条件的对局" if filtered else
                           "暂无战绩\n\n连接客户端后自动记录，也可手动补录或导入。")
        self.count.setText(f"共 {len(self.records)} 场")
        for i, match in enumerate(self.records):
            player = match.player
            minutes, seconds = divmod(match.duration_seconds, 60)
            summary = "\n".join((
                f"{_hero_name(repo, player.hero_id)} · {'胜利' if match.won else '失败'} · "
                f"{player.kills} / {player.deaths} / {player.assists} · {minutes:02d}:{seconds:02d}",
                _format_played_at(match.played_at),
                "、".join(_augment_name(repo, aid) for aid in player.augment_ids) or "未记录海克斯",
                match.notes,
            )).strip()
            item = QTableWidgetItem(summary)
            item.setToolTip(f"<qt>{escape(summary).replace(chr(10), '<br>')}</qt>")
            item.setData(Qt.UserRole, match)
            self.table.setItem(i, 0, item)
        if self.records:
            self.table.setCurrentCell(0, 0)

    def _add(self):
        MatchDialog(self.controller, parent=self).open()

    def _edit(self):
        if self.table.currentRow() >= 0:
            MatchDialog(self.controller, self.records[self.table.currentRow()], self).open()

    def _import_json(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入战绩（同一对局以导入内容为准）", "", "战绩文件 (*.json)")
        if path:
            try:
                count = self.controller.store.import_json(path)
                self.controller.history_changed.emit()
                self.controller.notice.emit(f"已合并 {count} 条战绩。")
            except (OSError, ValueError, DatabaseError) as exc:
                self.controller.notice.emit(f"导入失败，{exc}")

    def _export_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出全部战绩", "个人战绩.json", "战绩文件 (*.json)")
        if path:
            try:
                self.controller.store.export_json(path)
                self.controller.notice.emit("已导出全部战绩，文件中可能含玩家名称和备注。")
            except (OSError, ValueError, DatabaseError) as exc:
                self.controller.notice.emit(f"导出失败，{exc}")
