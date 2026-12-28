"""当前分段的英雄、海克斯双榜及内联攻略。"""

from PySide6.QtCore import QPropertyAnimation, QRect, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit,
    QScrollArea, QSizePolicy, QStyle, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ...engine.recommender import hero_tier
from ...models import LiveMatchState, LivePlayerState
from ..build_routes import rate_text, route_items, route_tooltip
from ..theme import (
    BAND_NAMES, CORE_BUILD_SOURCE, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, RED,
    ROLES, TEXT, TIER_COLORS, IconLabel, augment_effect, badge, button, card, clear_layout, display_hero,
    label, segments,
)
from .icon_delegate import CARD_LIST_STYLE, IconDelegate

_CENTER = Qt.AlignCenter
_LEFT = Qt.AlignVCenter | Qt.AlignLeft


class _Cell(QTableWidgetItem):
    def __init__(self, text, key, ident):
        super().__init__(text)
        self.key = key
        self.setData(Qt.UserRole, ident)

    def __lt__(self, other):
        return self.key < other.key


class _RankDelegate(IconDelegate):
    """表格保留按列排序及键盘选择，整行绘制为圆角卡片。"""

    def paint(self, painter, option, index):
        table = self.parent()
        rect, col, text = option.rect, index.column(), index.data()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(rect, Qt.IntersectClip)
        bg = "#192F49" if option.state & QStyle.State_MouseOver else "#102039"
        if option.state & QStyle.State_Selected:
            bg = "#17364A"
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(0, rect.top() + 2, table.viewport().width(), rect.height() - 4, 9, 9)
        font = option.font
        font.setPixelSize(12 if col in (0, 2, 4) else 13)
        font.setBold(True)
        painter.setFont(font)
        color = TEXT
        align = _CENTER
        if col == 0:
            color = GOLD if text in ("1", "2", "3") else MUTED
        elif col == 1:
            ident = index.data(Qt.UserRole)
            kind = table.kind
            icon_color = GOLD
            if kind == "augment":
                meta = self.controller.repo.get_augment(ident)
                icon_color = RARITY_COLORS[meta.rarity]
                painter.setBrush(QColor(icon_color))
                painter.drawRoundedRect(rect.x() + 1, rect.y() + 10, 3, rect.height() - 20, 1, 1)
                rect.adjust(10, 0, 0, 0)
            self.draw_icon(painter, QRect(rect.x(), rect.y() + 7, 32, 32), kind, ident, text, icon_color)
            rect.adjust(40, 0, -2, 0)
            align = _LEFT | Qt.TextWordWrap
        elif col == 2:
            color = TIER_COLORS.get(text, MUTED)
            fill = QColor(color)
            fill.setAlpha(34)
            painter.setBrush(fill)
            chip = QRect(0, 0, 32, 21)
            chip.moveCenter(rect.center())
            painter.drawRoundedRect(chip, 10, 10)
        elif col == 3:
            color = CYAN
        elif col == 4:
            color = RED if text.startswith("-") else CYAN
        painter.setPen(QColor(MUTED if text == "—" else color))
        painter.drawText(rect, align, text)
        painter.restore()


class TierListView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.selected_id = None
        self.top_heroes = ()
        self.wide = self._opened = False
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        self.list_panel = QWidget()
        self.detail_panel = card()
        for panel in (self.list_panel, self.detail_panel):
            panel.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        root.addWidget(self.list_panel, 1)
        root.addWidget(self.detail_panel, 1)
        left = QVBoxLayout(self.list_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)
        filters = QHBoxLayout()
        filters.setSpacing(5)
        switch, self.mode_group = segments(("英雄榜", "海克斯榜"))
        switch.setFixedWidth(126)
        self.hero_button, self.augment_button = (self.mode_group.button(i) for i in range(2))
        filters.addWidget(switch)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        filters.addWidget(self.search, 1)
        self.role_combo, self.rarity_combo = QComboBox(), QComboBox()
        for combo, entries, hint in ((self.role_combo, ROLES, "定位"), (self.rarity_combo, RARITY_NAMES, "稀有度")):
            combo.setFixedWidth(72)
            combo.setToolTip(f"按{hint}筛选")
            combo.addItem("全部", None)
            for key, name in entries.items():
                combo.addItem(name, key)
            combo.currentIndexChanged.connect(self.refresh)
            filters.addWidget(combo)
        left.addLayout(filters)
        self.table = table = QTableWidget(0, 5)
        table.kind = "hero"
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        table.setCursor(Qt.PointingHandCursor)
        table.setShowGrid(False)
        table.setMouseTracking(True)
        table.setStyleSheet(CARD_LIST_STYLE +
                            "QHeaderView::section { color:#96B0CB; background:#0A172A; font-size:11px; }")
        table.setItemDelegate(_RankDelegate(controller, table))
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(46)
        header = table.horizontalHeader()
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setFixedHeight(24)
        for col, width in ((0, 34), (2, 44), (3, 66), (4, 61)):
            table.setColumnWidth(col, width)
        left.addWidget(table, 1)
        self.empty = label("未找到匹配项，试试其他关键词或筛选条件。", 12, MUTED, wrap=True)
        self.empty.setAlignment(_CENTER)
        QVBoxLayout(table.viewport()).addWidget(self.empty)

        right = QVBoxLayout(self.detail_panel)
        right.setContentsMargins(10, 9, 10, 9)
        right.setSpacing(7)
        self.back_button = button("")
        self.back_button.clicked.connect(self._back)
        right.addWidget(self.back_button, 0, Qt.AlignLeft)
        self.detail_scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self.details = QVBoxLayout(content)
        self.details.setContentsMargins(0, 0, 2, 0)
        self.details.setSpacing(7)
        scroll.setWidget(content)
        right.addWidget(scroll, 1)
        self.simulate_button = button("体验三选一模拟", "primary")
        self.simulate_button.clicked.connect(self._simulate)
        right.addWidget(self.simulate_button)
        self.detail_panel.hide()

        self.mode_group.idClicked.connect(self._switch)
        self.search.textChanged.connect(self.refresh)
        self.search.returnPressed.connect(self._open)
        table.cellClicked.connect(self._open)
        table.cellActivated.connect(self._open)
        table.currentCellChanged.connect(self._select)
        controller.data_changed.connect(self.refresh)
        controller.band_changed.connect(self.refresh)
        controller.strategy_changed.connect(self._select)
        controller.phase_changed.connect(self._simulation_state)
        self._mode(0)

    def _switch(self, index):
        if (index == 1) != (self.table.kind == "augment"):
            self._mode(index)

    def _mode(self, index, ident=None):
        augments = index == 1
        self.mode_group.button(index).setChecked(True)
        self.table.kind = "augment" if augments else "hero"
        self.role_combo.setVisible(not augments)
        self.rarity_combo.setVisible(augments)
        self.table.setColumnHidden(0, augments)
        self.table.setColumnHidden(4, not augments)
        self.table.horizontalHeader().setSortIndicator(0, Qt.AscendingOrder)
        self.back_button.setText("← 返回海克斯榜" if augments else "← 返回英雄榜")
        self.simulate_button.setVisible(not augments)
        self.search.setPlaceholderText("搜索海克斯" if augments else "搜索英雄")
        with QSignalBlocker(self.search):
            self.search.clear()
        if ident is not None:
            combo = self.rarity_combo if augments else self.role_combo
            with QSignalBlocker(combo):
                combo.setCurrentIndex(0)
        self._opened = False
        self.selected_id = ident
        self.refresh()
        if ident is not None and self.selected_id == ident:
            self._open()
        else:
            self._panels()

    def show_hero(self, ident):
        self._mode(0, ident)

    def show_augment(self, ident):
        self._mode(1, ident)

    def set_wide(self, wide):
        self.wide = wide
        self._panels()
        if wide:
            self._select()

    def _panels(self):
        self.list_panel.setVisible(self.wide or not self._opened)
        self.detail_panel.setVisible(self.wide or self._opened)
        self.back_button.setVisible(not self.wide)

    def _open(self):
        if self.table.currentRow() < 0:
            return
        self._opened = True
        if self.wide:
            return
        self._select()
        self._panels()
        effect = QGraphicsOpacityEffect(self.detail_panel)
        self.detail_panel.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", effect)
        fade.setStartValue(.6)
        fade.setEndValue(1.)
        fade.setDuration(140)
        fade.finished.connect(lambda: self.detail_panel.setGraphicsEffect(None))
        fade.start()

    def _back(self):
        self._opened = False
        self._panels()
        self.table.setFocus()

    def _heroes(self, term):
        repo = self.controller.repo
        role = self.role_combo.currentData()
        # 上游英雄统计与静态名册可能更新不同步，离线时也保留完整名册。
        ids = dict.fromkeys([h.hero_id for h in repo.list_heroes()] + list(repo.list_champions()))
        for hid in ids:
            info = display_hero(repo, hid)
            if term not in f"{info.name} {info.title} {info.en_key}".casefold() or (role and role not in info.tags):
                continue
            h = repo.get_hero(hid)
            tier = hero_tier(h.win_rate) if h else "—"
            roles = " / ".join(ROLES.get(tag, tag) for tag in info.tags)
            tip = f"{info.name} · {info.title}   {info.en_key}   {roles}"
            if h:
                tip += f"\n登场率 {h.pick_rate:.2%} · {h.games:,} 场"
            yield hid, tip, (
                (str(h.rank), h.rank) if h else ("—", float("inf")),
                (info.name, info.name), (tier, tuple(TIER_COLORS).index(tier) if h else 6),
                (f"{h.win_rate:.2%}", h.win_rate) if h else ("—", -1),
            )

    def _augments(self, term):
        self._stats = {s.augment_id: s for s in self.controller.recommender.list_global_augments(
            rarity=self.rarity_combo.currentData(), query=term)}
        for rank, s in enumerate(self._stats.values(), 1):
            tip = f"{RARITY_NAMES[s.rarity]} · {s.name} · {s.total_games:,} 场"
            if s.total_games:
                tip += f"\n加权胜率 {s.weighted_win_rate:.2%} · 平均涨幅 {s.avg_delta_win_rate:+.2%}"
            yield s.augment_id, tip, (
                (str(rank), rank), (s.name, s.name),
                (s.tier, tuple(TIER_COLORS).index(s.tier)) if s.tier else ("—", 6),
                (f"{s.weighted_win_rate:.1%}", s.weighted_win_rate) if s.total_games else ("—", -1),
                (f"{s.avg_delta_win_rate:+.1%}", s.avg_delta_win_rate) if s.total_games else ("—", -2),
            )

    def refresh(self):
        table = self.table
        term = self.search.text().strip().casefold()
        augments = table.kind == "augment"
        rows = list(self._augments(term) if augments else self._heroes(term))
        name = "海克斯" if augments else "英雄"
        with QSignalBlocker(table):
            table.setSortingEnabled(False)
            table.setRowCount(0)
            table.setRowCount(len(rows))
            table.setHorizontalHeaderLabels(("#", f"{name} · {len(rows)}", "梯队",
                                             "加权胜率" if augments else "胜率", "平均涨幅"))
            for row, (ident, tip, cells) in enumerate(rows):
                for col, (text, key) in enumerate(cells):
                    item = _Cell(text, key, ident)
                    item.setToolTip(tip)
                    table.setItem(row, col, item)
            table.setSortingEnabled(True)
            if rows:
                selected = next((i for i in range(len(rows)) if self._id(i) == self.selected_id), 0)
                table.setCurrentCell(selected, 1)
        self.empty.setVisible(not rows)
        self._select()

    def _id(self, row):
        return self.table.item(row, 0).data(Qt.UserRole) if row >= 0 else None

    def _select(self):
        self.selected_id = self._id(self.table.currentRow())
        self._simulation_state()
        self.top_heroes = ()
        if not (self.wide or self._opened):
            return
        clear_layout(self.details)
        self.detail_scroll.verticalScrollBar().setValue(0)
        if self.selected_id is not None:
            if self.table.kind == "hero":
                self._hero_detail(self.selected_id)
            else:
                self._augment_detail(self._stats[self.selected_id])
        self.details.addStretch()

    def _simulation_state(self):
        c = self.controller
        busy = not c.demo and (c.phase in ("ChampSelect", "GameStart", "InProgress", "Augment")
                               or (c.phase == "Disconnected" and c.in_game))
        available = self.table.kind == "hero" and self.selected_id and c.repo.get_hero(self.selected_id)
        self.simulate_button.setEnabled(bool(available) and not busy)
        self.simulate_button.setToolTip("真实选人或对局中无法切换演练" if busy else
                                        "开启演练模式，抽取三张同稀有度海克斯" if available else "当前分段暂无样本")

    def _hero_detail(self, hid):
        c = self.controller
        repo = c.repo
        hero = repo.get_hero(hid)
        meta = display_hero(repo, hid)
        grade = hero_tier(hero.win_rate) if hero else None
        header = QGridLayout()
        header.setHorizontalSpacing(6)
        header.setVerticalSpacing(2)
        header.setColumnStretch(1, 1)
        header.addWidget(IconLabel(c, "hero", hid, 46, TIER_COLORS.get(grade, GOLD)), 0, 0, 2, 1)
        header.addWidget(label(meta.name, 16, TEXT, True, True), 0, 1)
        roles = " / ".join(ROLES.get(t, t) for t in meta.tags)
        header.addWidget(label(f"{meta.title} · {roles}", 12, MUTED, wrap=True), 1, 1, 1, 3)
        if hero:
            header.addWidget(label(f"{hero.win_rate:.2%}", 16, CYAN, True), 0, 2)
            header.addWidget(badge(grade, TIER_COLORS[grade]), 0, 3)
        self.details.addLayout(header)
        if not hero:
            self.details.addWidget(label("当前分段暂无统计，可同步数据或导入完整离线包。", 13, MUTED, wrap=True))
        else:
            self.details.addWidget(label(
                f"{BAND_NAMES[repo.band]} · 登场率 {hero.pick_rate:.2%} · {hero.games:,} 场", 12, MUTED))
        self._equipment(hid)
        self._top_augments(hid)

    def _equipment(self, hid):
        c = self.controller
        advice = c.recommender.recommend_live_build(LiveMatchState(LivePlayerState(hid)))
        routes = advice.routes
        row = QHBoxLayout()
        row.addWidget(label("核心三件套", 13, GOLD, True))
        row.addStretch()
        row.addWidget(label("点击查看装备名称" if routes else "暂无样本", 11, MUTED))
        self.details.addLayout(row)
        if routes:
            # 榜单供赛前比较。查看任意英雄都不改动本局的固定方案。
            choices = QWidget()
            column = QVBoxLayout(choices)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(4)
            group = QButtonGroup(choices)
            for route in routes:
                choice = button("")
                choice.setObjectName("compareRoute")
                choice.setCheckable(True)
                choice.setStyleSheet("QPushButton { min-height:46px; padding:0; border-radius:8px; }")
                choice.setAccessibleName(route_tooltip(c.repo, route))
                choice.setToolTip(choice.accessibleName())
                group.addButton(choice, route.index)
                grid = QGridLayout(choice)
                grid.setContentsMargins(9, 4, 9, 4)
                grid.setVerticalSpacing(0)
                grid.setHorizontalSpacing(5)
                grid.setColumnStretch(0, 1)
                grid.addWidget(label(route.label, 13, TEXT, True), 0, 0)
                grid.addWidget(label(f"胜率 {rate_text(route.win_rate)}", 12, CYAN, True), 0, 1)
                stats = f"登场率 {rate_text(route.pick_rate)}   ·   {route.games:,} 场"
                grid.addWidget(label(stats, 11, MUTED), 1, 0, 1, 2)
                for i, iid in enumerate(route.items):
                    grid.addWidget(IconLabel(c, "item", iid, 28), 0, i + 2, 2, 1)
                column.addWidget(choice)
            group.button(advice.selected_route_index).setChecked(True)
            names = label(route_items(c.repo, routes[advice.selected_route_index]), 12, GOLD, wrap=True)
            group.idClicked.connect(lambda i: names.setText(route_items(c.repo, routes[i])))
            column.addWidget(names)
            self.details.addWidget(choices)
            self.details.addWidget(label(CORE_BUILD_SOURCE, 11, MUTED, wrap=True))
        combo = " + ".join(advice.spell_combo.spell_names) if advice.spell_combo else "暂无样本"
        self.details.addWidget(label(f"召唤师技能    {combo}", 12, TEXT, True, True))

    def _top_augments(self, hid):
        c = self.controller
        repo = c.repo
        heading = QHBoxLayout()
        heading.addWidget(label("优选海克斯", 13, GOLD, True))
        heading.addStretch()
        heading.addWidget(label("平滑胜率 / 梯队", 11, MUTED))
        self.details.addLayout(heading)
        stats = repo.get_normal_hero_augments(hid)
        ranked = c.recommender.recommend_augments(
            hid, (s.augment_id for s in stats if s.games), strategy=c.settings.strategy)
        grid = QGridLayout()
        grid.setVerticalSpacing(4)
        grid.setHorizontalSpacing(5)
        grid.setColumnStretch(2, 1)
        row = 0
        for rarity, title in RARITY_NAMES.items():
            top = [r for r in ranked if repo.get_augment(r.augment_id).rarity == rarity][:3]
            grid.addWidget(badge(title, RARITY_COLORS[rarity]), row, 0, max(1, len(top)), 1, _CENTER)
            if not top:
                grid.addWidget(label("暂无样本", 12, MUTED), row, 1, 1, 4)
                row += 1
            for rec in top:
                aug = repo.get_augment(rec.augment_id)
                name = label(aug.name, 12, TEXT, wrap=True)
                name.setToolTip(f"{rec.games:,} 场 · 原始胜率 {rec.raw_win_rate:.2%}\n{augment_effect(aug)}")
                grid.addWidget(IconLabel(c, "augment", aug.augment_id, 21, RARITY_COLORS[rarity]), row, 1)
                grid.addWidget(name, row, 2)
                grid.addWidget(label(f"{rec.smoothed_win_rate:.2%}", 12, CYAN), row, 3)
                grid.addWidget(badge(rec.tier, TIER_COLORS[rec.tier]), row, 4, _CENTER)
                row += 1
        self.details.addLayout(grid)

    def _augment_detail(self, stat):
        c = self.controller
        meta = c.repo.get_augment(stat.augment_id)
        color = RARITY_COLORS[stat.rarity]
        header = QHBoxLayout()
        header.addWidget(IconLabel(c, "augment", stat.augment_id, 44, color))
        header.addWidget(label(stat.name, 16, TEXT, True, True), 1)
        header.addWidget(badge(RARITY_NAMES[stat.rarity], color))
        if stat.tier:
            header.addWidget(badge(stat.tier, TIER_COLORS[stat.tier]))
        self.details.addLayout(header)
        if stat.total_games:
            numbers = QGridLayout()
            for col, (title, value, tint) in enumerate((
                ("加权胜率", f"{stat.weighted_win_rate:.2%}", CYAN),
                ("平均涨幅", f"{stat.avg_delta_win_rate:+.2%}", RED if stat.avg_delta_win_rate < 0 else CYAN),
                ("总场次", f"{stat.total_games:,}", TEXT),
            )):
                numbers.addWidget(label(title, 11, MUTED), 0, col, _CENTER)
                numbers.addWidget(label(value, 15, tint, True), 1, col, _CENTER)
            self.details.addLayout(numbers)
        else:
            self.details.addWidget(label("当前分段暂无统计", 12, MUTED))
        self.details.addWidget(label(augment_effect(meta), 12, TEXT, wrap=True))
        self.top_heroes = stat.top_heroes
        self.details.addWidget(label("适配英雄 · TOP 10", 13, GOLD, True))
        if not self.top_heroes:
            self.details.addWidget(label("暂无达到 50 场的英雄样本。", 12, MUTED))
            return
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setVerticalSpacing(5)
        grid.setHorizontalSpacing(8)
        grid.addWidget(label("英雄", 11, MUTED), 0, 0, 1, 2)
        for col, title in enumerate(("平滑胜率", "涨幅", "场次"), 2):
            grid.addWidget(label(title, 11, MUTED), 0, col, Qt.AlignRight)
        for row, (hid, wr, delta, games) in enumerate(self.top_heroes, 1):
            grid.addWidget(IconLabel(c, "hero", hid, 25), row, 0)
            grid.addWidget(label(display_hero(c.repo, hid).name, 12, TEXT, wrap=True), row, 1)
            grid.addWidget(label(f"{wr:.1%}", 12, TEXT, True), row, 2, Qt.AlignRight)
            grid.addWidget(label(f"{delta:+.1%}", 12, CYAN if delta >= 0 else RED), row, 3, Qt.AlignRight)
            grid.addWidget(label(f"{games:,}", 12, MUTED), row, 4, Qt.AlignRight)
        self.details.addLayout(grid)

    def _simulate(self):
        if not self.simulate_button.isEnabled():
            return
        c = self.controller
        if not c.demo:
            c.set_demo(True)
        elif c.live_match or c.picked_ids:
            # 离开上一场演练的实时快照，避免串用旧英雄的装备和已选海克斯。
            c.demo_select()
        c.set_hero(self.selected_id)
        c.demo_draw()
        c.navigate.emit(0)
