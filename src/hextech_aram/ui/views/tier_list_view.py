"""英雄统计与分段推荐。离线样本以静态英雄名册补全，缺失胜率显示为破折号。"""

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit,
    QScrollArea, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ...engine.build import first_core_items
from ...engine.recommender import hero_tier
from ..theme import (
    CORE_BUILD_SOURCE, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, ROLES, TEXT, TIER_COLORS,
    IconLabel, badge, button, card, clear_layout, label,
)

_TIERS = ("S+", "S", "A", "B", "C", "D")
_CENTER = Qt.AlignmentFlag.AlignCenter


class _Cell(QTableWidgetItem):
    """用原始数值排序，保留展示用的百分数和千分位。"""

    def __init__(self, text, key, hero_id):
        super().__init__(text)
        self.key = key
        self.setTextAlignment(_CENTER)
        self.setData(Qt.ItemDataRole.UserRole, hero_id)

    def __lt__(self, other):
        return self.key < other.key


class _TierDelegate(QStyledItemDelegate):
    """仅绘制可见行的梯队徽章，表格排序和选择仍由 Qt 处理。"""

    def paint(self, painter, option, index):
        grade = index.data()
        if grade not in TIER_COLORS:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        QApplication.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        color = QColor(TIER_COLORS[grade])
        fill = QColor(color)
        fill.setAlpha(38)
        rect = opt.rect.adjusted(0, 0, -1, -1)
        rect.setSize(rect.size().boundedTo(QSize(38, 22)))
        rect.moveCenter(opt.rect.center())
        painter.setBrush(fill)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(color)
        font = opt.font
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, _CENTER, grade)
        painter.restore()


class _HeroTable(QTableWidget):
    """为排序箭头和长英雄名预留空间，按可视区域分配其余列宽。"""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        extra = max(0, width - 398)
        for col, base, share in ((0, 48, 10), (2, 48, 10), (3, 64, 14), (4, 64, 14), (5, 82, 18)):
            self.setColumnWidth(col, base + extra * share // 100)


class TierListView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.selected_id = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(9)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        filters.addWidget(label("英雄胜率榜", 19, TEXT, True))
        self.count = label("", 12, MUTED)
        filters.addWidget(self.count)
        filters.addStretch()
        self.search = QLineEdit(placeholderText="搜索英雄、称号或英文名")
        self.search.setMinimumWidth(176)
        self.search.setClearButtonEnabled(True)
        self.role_combo = QComboBox()
        self.role_combo.addItem("全部定位", None)
        for key in ("Fighter", "Tank", "Mage", "Assassin", "Marksman", "Support"):
            self.role_combo.addItem(ROLES[key], key)
        self.tier_combo = QComboBox()
        self.tier_combo.addItem("全部梯队", None)
        for grade in _TIERS:
            self.tier_combo.addItem(grade, grade)
        for widget in (self.search, self.role_combo, self.tier_combo):
            filters.addWidget(widget)
        root.addLayout(filters)

        body = QHBoxLayout()
        body.setSpacing(9)
        self.table = table = _HeroTable(0, 6)
        table.setHorizontalHeaderLabels(["排名", "英雄", "梯队", "胜率", "登场率", "场次"])
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setItemDelegateForColumn(2, _TierDelegate(table))
        table.verticalHeader().hide()
        table.verticalHeader().setMinimumSectionSize(32)
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header = table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(40)
        header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        table.setMinimumSize(410, 270)
        body.addWidget(table, 64)

        detail = card(highlight=True)
        detail.setMinimumWidth(225)
        panel = QVBoxLayout(detail)
        panel.setContentsMargins(9, 9, 9, 9)
        panel.setSpacing(6)
        self.detail_scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        self.details = QVBoxLayout(content)
        self.details.setContentsMargins(0, 0, 0, 0)
        self.details.setSpacing(6)
        scroll.setWidget(content)
        panel.addWidget(scroll, 1)
        self.simulate_button = button("去海克斯模拟", "primary")
        self.simulate_button.clicked.connect(self._simulate)
        panel.addWidget(self.simulate_button)
        body.addWidget(detail, 36)
        root.addLayout(body, 1)

        self.search.textChanged.connect(self.refresh)
        self.role_combo.currentIndexChanged.connect(self.refresh)
        self.tier_combo.currentIndexChanged.connect(self.refresh)
        table.currentCellChanged.connect(self._select)
        controller.data_changed.connect(self.refresh)
        controller.band_changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        repo = self.controller.repo
        term = self.search.text().strip().casefold()
        role = self.role_combo.currentData()
        tier = self.tier_combo.currentData()
        # 上游英雄统计与静态名册可能更新不同步，任一来源独有的英雄都要保留。
        ids = dict.fromkeys([h.hero_id for h in repo.list_heroes()] + list(repo.list_champions()))
        table = self.table
        with QSignalBlocker(table):
            table.setSortingEnabled(False)
            table.setRowCount(0)
            samples = 0
            for hid in ids:
                h = repo.get_hero(hid)
                info = h or repo.get_champion(hid)
                name, title = (h.name, h.title) if h else (info.title or info.name, info.name)
                if term not in f"{name} {title} {info.en_key}".casefold() or (role and role not in info.tags):
                    continue
                grade = hero_tier(h.win_rate) if h else "—"
                if tier and grade != tier:
                    continue
                row = table.rowCount()
                table.insertRow(row)
                samples += int(h is not None)
                values = (
                    (str(h.rank), h.rank) if h else ("—", float("inf")),
                    (name, name),
                    (grade, _TIERS.index(grade) if h else len(_TIERS)),
                    (f"{h.win_rate:.2%}", h.win_rate) if h else ("—", -1),
                    (f"{h.pick_rate:.2%}", h.pick_rate) if h else ("—", -1),
                    (f"{h.games:,}", h.games) if h else ("—", -1),
                )
                roles = " / ".join(ROLES.get(tag, tag) for tag in info.tags)
                for col, (text, key) in enumerate(values):
                    cell = _Cell(text, key, hid)
                    cell.setToolTip(f"{name} · {title}   {info.en_key}   {roles}")
                    if col == 3 and h:
                        cell.setForeground(QColor(CYAN))
                    table.setItem(row, col, cell)
            table.setSortingEnabled(True)
            n = table.rowCount()
            self.count.setText(f"{n} 位英雄" if n == samples else f"{n} 位 · {samples} 位有统计")
            if n:
                selected = next((i for i in range(n) if self._hero_at(i) == self.selected_id), 0)
                table.setCurrentCell(selected, 1)
        self._select()

    def _hero_at(self, row):
        return self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)

    def _select(self):
        c = self.controller
        repo = c.repo
        row = self.table.currentRow()
        clear_layout(self.details)
        self.detail_scroll.verticalScrollBar().setValue(0)
        self.simulate_button.setEnabled(row >= 0)
        if row < 0:
            self.details.addWidget(label("没有匹配的英雄，请调整搜索或筛选条件。", 14, MUTED, wrap=True))
            self.details.addStretch()
            return
        self.selected_id = hid = self._hero_at(row)
        hero = repo.get_hero(hid)
        meta = hero or repo.get_champion(hid)
        name, title = (hero.name, hero.title) if hero else (meta.title or meta.name, meta.name)
        grade = hero_tier(hero.win_rate) if hero else None
        header = QGridLayout()
        header.setHorizontalSpacing(5)
        header.setVerticalSpacing(1)
        header.setColumnStretch(1, 1)
        icon = IconLabel(c, "hero", hid, 40, border_color=TIER_COLORS.get(grade, GOLD))
        header.addWidget(icon, 0, 0, 2, 1)
        header.addWidget(label(name, 16, TEXT, True, True), 0, 1)
        roles = " / ".join(ROLES.get(t, t) for t in meta.tags)
        header.addWidget(label(f"{title} · {roles}", 12, MUTED, wrap=True), 1, 1, 1, 3)
        if hero:
            header.addWidget(label(f"{hero.win_rate:.2%}", 16, CYAN, True), 0, 2)
            header.addWidget(badge(grade, TIER_COLORS[grade]), 0, 3)
        self.details.addLayout(header)
        if not hero:
            self.details.addWidget(label("当前分段暂无统计，可同步数据或导入完整离线包。", 13, MUTED, wrap=True))
        self._top_augments(hid)
        self._equipment(hid)
        spells = repo.get_hero_spells(hid)
        combo = " + ".join(spells[0].spell_names) if spells else "暂无样本"
        self.details.addWidget(label(f"召唤师技能    {combo}", 12, TEXT, True, True))
        self.details.addStretch()

    def _top_augments(self, hid):
        c = self.controller
        repo = c.repo
        heading = QHBoxLayout()
        heading.addWidget(label("优选海克斯", 14, GOLD, True))
        heading.addStretch()
        heading.addWidget(label("平滑胜率 / 梯队", 12, MUTED))
        self.details.addLayout(heading)
        stats = repo.get_hero_augments(hid)
        ranked = c.recommender.recommend_augments(hid, (s.augment_id for s in stats if s.games))
        grid = QGridLayout()
        grid.setVerticalSpacing(4)
        grid.setHorizontalSpacing(4)
        grid.setColumnStretch(2, 1)
        row = 0
        for rarity in ("prismatic", "gold", "silver"):
            top = [r for r in ranked if repo.get_augment(r.augment_id).rarity == rarity][:3]
            tag = badge(RARITY_NAMES[rarity], RARITY_COLORS[rarity])
            grid.addWidget(tag, row, 0, max(1, len(top)), 1, _CENTER)
            if not top:
                grid.addWidget(label("暂无样本", 13, MUTED), row, 1, 1, 4)
                row += 1
                continue
            for rec in top:
                aug = repo.get_augment(rec.augment_id)
                name = label(aug.name, 12, TEXT, wrap=True)
                name.setToolTip(f"{rec.games:,} 场   ·   原始胜率 {rec.raw_win_rate:.2%}\n{aug.description}")
                grid.addWidget(IconLabel(c, "augment", aug.augment_id, 20,
                                         border_color=RARITY_COLORS[rarity]), row, 1)
                grid.addWidget(name, row, 2)
                grid.addWidget(label(f"{rec.smoothed_win_rate:.2%}", 12, CYAN), row, 3)
                grid.addWidget(badge(rec.tier, TIER_COLORS[rec.tier]), row, 4, _CENTER)
                row += 1
        self.details.addLayout(grid)

    def _equipment(self, hid):
        c = self.controller
        repo = c.repo
        core = first_core_items(repo, hid)
        popular = [s.item_id for s in repo.get_hero_items(hid)
                   if repo.get_item(s.item_id).category == "complete_equipment"][:3]
        grid = QGridLayout()
        grid.setVerticalSpacing(5)
        grid.setHorizontalSpacing(3)
        for row, (title, ids) in enumerate((("核心", core), ("热门", popular))):
            grid.addWidget(label(title, 12, GOLD, True), row, 0)
            if not ids:
                grid.addWidget(label("暂无样本", 13, MUTED), row, 1, 1, 3)
            for col, ident in enumerate(ids, 1):
                piece = QVBoxLayout()
                piece.setSpacing(2)
                icon = IconLabel(c, "item", ident, 23, border_color=GOLD if not row else MUTED)
                piece.addWidget(icon, 0, _CENTER)
                name = label(repo.get_item(ident).name, 12, TEXT, wrap=True)
                name.setAlignment(_CENTER)
                piece.addWidget(name)
                grid.addLayout(piece, row, col)
                grid.setColumnStretch(col, 1)
        self.details.addLayout(grid)
        if core:
            self.details.addWidget(label(CORE_BUILD_SOURCE, 12, MUTED, wrap=True))

    def _simulate(self):
        if self.selected_id is None:
            return
        c = self.controller
        c.set_hero(self.selected_id)
        c.navigate.emit(1)
        if c.demo and c.repo.get_hero(self.selected_id):
            c.demo_draw()
