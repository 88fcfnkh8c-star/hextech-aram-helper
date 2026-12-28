"""局内条、海克斯候选与按装备进度刷新的对策。展开战况时才渲染双方装备。"""

from math import ceil

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QBoxLayout, QGridLayout, QHBoxLayout, QLayout, QProgressBar, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..build_routes import route_switcher
from ..theme import (
    AMBER, BORDER, CYAN, GOLD, MUTED, PURPLE, RARITY_COLORS, RARITY_NAMES, RED, TEXT,
    IconLabel, augment_effect, button, card, clear_layout, display_hero, label,
)
from .augment_picker_view import AugmentPickerView


def _item_name(repo, iid):
    item = repo.get_item(iid)
    return item.name if item else f"装备 {iid}"


_SLOTS, _ICON, _GAP = 6, 18, 1


def _roster_columns(row, scores, inventory, status):
    """表头与每位玩家共用列宽，仅英雄名随卡片宽度伸缩。"""
    row.setSpacing(4)
    # 三个数字分别居中，换成两位数或三位数时斜杠和相邻列都不跳动。
    kda = QWidget()
    stats = QHBoxLayout(kda)
    stats.setContentsMargins(0, 0, 0, 0)
    stats.setSpacing(0)
    for i, value in enumerate(scores):
        if i:
            stats.addWidget(label("/", 11, MUTED))
        value.setAlignment(Qt.AlignCenter)
        stats.addWidget(value, 1)
    kda.setToolTip("击杀 / 死亡 / 助攻")
    kda.setFixedWidth(78)
    inventory.setFixedWidth(_SLOTS * _ICON + (_SLOTS - 1) * _GAP)
    status.setFixedWidth(28)
    status.setAlignment(Qt.AlignCenter)
    for widget in (kda, inventory, status):
        row.addWidget(widget)


class _PlayerRow(QWidget):
    """轮询只更新读数，购买新装备或换人时才会请求图标。"""

    def __init__(self, controller, player, is_me):
        super().__init__()
        self.controller = controller
        self._items = None
        self._hero = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.portrait = IconLabel(controller, "hero", player.hero_id, 26, border_color=CYAN if is_me else None)
        row.addWidget(self.portrait)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        self.name = label("", 12, CYAN if is_me else TEXT, True)
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.level = label("", 11, MUTED)
        identity.addWidget(self.name)
        identity.addWidget(self.level)
        row.addLayout(identity, 1)

        self.kda = [label("", 12, TEXT, True) for _ in range(3)]
        items = QWidget()
        self.inventory = QHBoxLayout(items)
        self.inventory.setContentsMargins(0, 0, 0, 0)
        self.inventory.setSpacing(_GAP)
        self.inventory.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.status = label("", 11, MUTED, True)
        _roster_columns(row, self.kda, items, self.status)
        self.is_me = is_me
        self.refresh(player)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_name()

    def _fit_name(self):
        self.name.setText(self.name.fontMetrics().elidedText(self._full_name, Qt.ElideRight, self.name.width()))

    def refresh(self, player):
        c = self.controller
        version = id(c.repo.bundle)
        hid = player.hero_id
        if self._hero != (version, hid):
            if self._hero:
                self.portrait.set_icon(hid)
            self._hero = (version, hid)
            hero = display_hero(c.repo, hid)
            self._full_name = hero.name if hero else "未知英雄"
            self._fit_name()
        self.name.setToolTip(f"{self._full_name}\n{player.summoner_name}".strip())
        self.level.setText(("我 · " if self.is_me else "") + f"{player.level} 级")
        for value, number in zip(self.kda, (player.kills, player.deaths, player.assists)):
            value.setText(str(number))
        remaining = ceil(player.respawn_timer)
        status = (f"{remaining}s" if remaining > 0 else "阵亡") if player.is_dead else "●"
        if self.status.text() != status:
            self.status.setText(status)
            self.status.setToolTip("等待复活" if player.is_dead else "存活")
            color = RED if player.is_dead else "#68E6A4"
            self.status.setStyleSheet(f"color:{color}; font-size:11px; font-weight:700")
        if self._items == (version, player.item_ids):
            return
        self._items = (version, player.item_ids)
        clear_layout(self.inventory)
        names = [_item_name(c.repo, iid) for iid in player.item_ids]
        self.setToolTip("  ·  ".join(names))
        for iid, name in zip(player.item_ids[:_SLOTS], names):
            icon = IconLabel(c, "item", iid, _ICON)
            icon.setToolTip(name)
            self.inventory.addWidget(icon)
        if not names:
            self.inventory.addWidget(label("暂无装备", 11, MUTED))


class LiveMatchView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = c = controller
        self._route = self._identity = self._top_key = None
        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetMinimumSize)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.header = QWidget()
        row = QHBoxLayout(self.header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.portrait = IconLabel(c, "hero", c.hero_id, 36, border_color=GOLD)
        row.addWidget(self.portrait)
        details = QVBoxLayout()
        details.setSpacing(0)
        self.name = label("", 14, TEXT, True, True)
        details.addWidget(self.name)
        info = QHBoxLayout()
        info.setSpacing(8)
        self.clock = label("", 11, MUTED, True)
        self.score = label("", 11, CYAN, True)
        info.addWidget(self.clock)
        info.addWidget(self.score)
        info.addStretch()
        details.addLayout(info)
        row.addLayout(details, 1)
        self.ocr_button = button("")
        self.ocr_button.clicked.connect(lambda: c.request_ocr())
        row.addWidget(self.ocr_button)
        self.quick_button = button("快搜")
        self.quick_button.setCheckable(True)
        self.quick_button.setToolTip("本局已选海克斯 / 手动快搜 3 槽")
        row.addWidget(self.quick_button)
        root.addWidget(self.header)
        self.picker_view = AugmentPickerView(c)
        self.quick_button.toggled.connect(self.picker_view.quick.setVisible)
        root.addWidget(self.picker_view)

        self.route = QVBoxLayout()
        root.addLayout(self.route)
        self.threat = self._threat_card()
        root.addWidget(self.threat)
        self.team_button = button("敌我 10 人实时战况  ▾")
        self.team_button.setCheckable(True)
        self.team_button.toggled.connect(self._toggle_teams)
        root.addWidget(self.team_button)
        self.boards = []
        self.team_titles = []
        self.teams = QWidget()
        self.columns = QBoxLayout(QBoxLayout.TopToBottom, self.teams)
        self.columns.setContentsMargins(0, 0, 0, 0)
        for name, color in (("我方", CYAN), ("敌方", RED)):
            panel = card()
            col = QVBoxLayout(panel)
            col.setContentsMargins(6, 6, 6, 6)
            col.setSpacing(4)
            title = QHBoxLayout()
            heading = label(name, 13, color, True)
            self.team_titles.append(heading)
            title.addWidget(heading, 1)
            kda = [label(key, 11, MUTED) for key in "KDA"]
            _roster_columns(title, kda, label("装备", 11, MUTED), label("复活", 11, MUTED))
            col.addLayout(title)
            members = QVBoxLayout()
            members.setSpacing(4)
            col.addLayout(members)
            col.addStretch()
            self.boards.append(members)
            self.columns.addWidget(panel, 1)
        self.teams.hide()
        root.addWidget(self.teams)

        self.top_augments = card()
        self.top_rows = QGridLayout(self.top_augments)
        self.top_rows.setContentsMargins(10, 7, 10, 7)
        self.top_rows.setHorizontalSpacing(10)
        self.top_rows.setVerticalSpacing(4)
        self.top_rows.setColumnStretch(2, 1)
        root.addWidget(self.top_augments, 1)

        self.summary = card(highlight=True)
        prompt = QVBoxLayout(self.summary)
        prompt.setContentsMargins(16, 18, 16, 18)
        prompt.setSpacing(8)
        self.headline = label("", 18, GOLD, True)
        self.result = label("", 15, TEXT, True, True)
        self.hint = label("", 13, MUTED, wrap=True)
        self.history_button = button("查看战绩  →")
        self.history_button.clicked.connect(lambda: c.navigate.emit(2))
        prompt.addWidget(self.headline)
        prompt.addWidget(self.result)
        prompt.addWidget(self.hint)
        prompt.addWidget(self.history_button, 0, Qt.AlignLeft)
        root.addWidget(self.summary)
        root.addStretch()

        c.ocr_busy_changed.connect(self._show_ocr)
        c.settings_changed.connect(self._show_ocr)
        c.live_changed.connect(self.refresh)
        c.hero_changed.connect(self.refresh)
        c.mode_changed.connect(self.refresh)
        c.phase_changed.connect(self._change_phase)
        c.recommendations_changed.connect(self.refresh)
        self._show_ocr()
        self.refresh()

    def set_wide(self, wide):
        self.columns.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)

    def _show_ocr(self):
        c = self.controller
        hotkey = c.settings.ocr_hotkey
        self.ocr_button.setToolTip(f"截屏识别海克斯（{hotkey}）")
        shortcut = f"{hotkey} " if len(hotkey) <= 3 else ""
        self.ocr_button.setText("识别中…" if c.ocr_busy else f"{shortcut}识图")
        self.ocr_button.setEnabled(not c.ocr_busy)

    def _change_phase(self):
        if self.controller.phase not in ("Augment", "InProgress"):
            self.quick_button.setChecked(False)
            self.team_button.setChecked(False)
        self.refresh()

    def _toggle_teams(self, expanded):
        self.team_button.setText("敌我 10 人实时战况  " + ("▴" if expanded else "▾"))
        self.refresh()
        if expanded:
            # 等待滚动区完成重排，仅在展开时定位，轮询不打断用户滚动。
            QTimer.singleShot(0, self, self._reveal_teams)

    def _reveal_teams(self):
        viewport = self.parentWidget()
        scroll = viewport.parentWidget() if viewport else None
        if isinstance(scroll, QScrollArea) and self.teams.isVisible():
            scroll.ensureWidgetVisible(self.teams, 0, 5)
            scroll.ensureWidgetVisible(self.team_button, 0, 0)

    def _threat_card(self):
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 7, 10, 9)
        layout.setSpacing(5)
        header = QHBoxLayout()
        header.addWidget(label("敌方威胁", 13, GOLD, True))
        self.strategy = label("", 12, TEXT, wrap=True)
        self.strategy.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.strategy, 1)
        layout.addLayout(header)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.threat_bars = []
        self.counts = []
        for name, color in (("物理", RED), ("法术", PURPLE), ("坦度", AMBER), ("回复", CYAN)):
            section = QVBoxLayout()
            section.setSpacing(2)
            title = QHBoxLayout()
            title.addWidget(label(name, 11, MUTED))
            title.addStretch()
            count = label("", 11, color, True)
            self.counts.append(count)
            title.addWidget(count)
            section.addLayout(title)
            bar = QProgressBar()
            bar.setMinimumWidth(1)
            bar.setFixedHeight(4)
            bar.setTextVisible(False)
            bar.setStyleSheet(f"QProgressBar {{background: {BORDER}; border: none; border-radius: 2px}}"
                              f"QProgressBar::chunk {{background: {color}; border-radius: 2px}}")
            section.addWidget(bar)
            self.threat_bars.append(bar)
            row.addLayout(section, 1)
        layout.addLayout(row)
        return panel

    def refresh(self):
        c = self.controller
        live, advice = c.live_match, c.build_advice
        if c.identity_unconfirmed or c.is_loading:
            live, advice = None, None
        ended = c.phase == "EndOfGame" and not c.has_offer
        self.summary.setVisible(ended)
        self.header.setVisible(not ended)
        self.picker_view.setVisible(not ended)
        self.team_button.setVisible(bool(live))
        self.teams.setVisible(bool(live) and self.team_button.isChecked())
        self.threat.setVisible(bool(live))
        self._show_top_augments()
        if ended:
            self._end()
        elif c.phase in ("GameStart", "InProgress", "Augment") or c.has_offer:
            self._header(live)
            # 选人后直接演练三选一时尚无实战快照，仅展示该英雄的出装。
            if (advice is None and not c.identity_unconfirmed and not c.is_loading
                    and (c.phase == "Augment" or c.has_offer)):
                advice = c.recommend_current_build()
        key = (id(c.repo.bundle), advice, c.picked_ids, c.selected_build_index, c.has_offer)
        if key != self._route:
            self._route = key
            clear_layout(self.route)
            if advice:
                self.route.addWidget(self._build_card(advice, c.picked_ids))
        if live and self.team_button.isChecked():
            self._teams(live)
        if not live or not advice:
            return
        threat = advice.threats
        stats = (threat.physical, threat.magic, threat.frontline, threat.healing)
        total = len(live.enemies)
        for bar, number, count in zip(self.threat_bars, self.counts, stats):
            bar.setRange(0, total or 5)
            bar.setValue(count)
            number.setText(f"{count}/{total}" if total else "—")
        plans = ["补护甲", "补魔抗", "补穿透", "补重伤"]
        plan = " · ".join(s for s, n, limit in zip(plans, stats, (2, 2, 2, 1)) if n >= limit)
        self.strategy.setText(plan or ("按核心路线发育" if total else "等待敌方数据"))
        self.strategy.setToolTip(advice.threat_summary)

    def _show_top_augments(self):
        c = self.controller
        if c.has_offer or not c.live_match or c.phase == "EndOfGame" or c.identity_unconfirmed or c.is_loading:
            self.top_augments.hide()
            return

        # 战况轮询时复用四行，仅在影响推荐的输入变化时重排。
        key = (id(c.repo.bundle), c.repo.band, c.settings.strategy, c.hero_id, c.picked_ids)
        if key == self._top_key:
            self.top_augments.setVisible(bool(self.top_rows.count()))
            return
        self._top_key = key
        clear_layout(self.top_rows)
        stats = c.repo.get_normal_hero_augments(c.hero_id)
        best = c.recommender.recommend_augments(
            c.hero_id, (s.augment_id for s in stats if s.games), c.picked_ids, strategy=c.settings.strategy,
        )[:4]
        self.top_augments.setVisible(bool(best))
        if not best:
            return

        # 低矮窗口先收紧行距，宽松时最多给标题和每条推荐各留 36、47 像素。
        self.top_augments.setMaximumHeight(36 + 47 * len(best))
        title = label(f"本英雄优选海克斯 Top {len(best)}", 13, GOLD, True)
        self.top_rows.addWidget(title, 0, 0, 1, 4)
        self.top_rows.addWidget(label("平滑胜率", 11, MUTED), 0, 4, Qt.AlignRight)
        for i in range(1, 5):
            self.top_rows.setRowStretch(i, int(i <= len(best)))
        for i, rec in enumerate(best, 1):
            meta = c.repo.get_augment(rec.augment_id)
            color = RARITY_COLORS[meta.rarity]
            tip = f"{meta.name} · {rec.games:,} 场 · 平滑胜率 {rec.smoothed_win_rate:.2%}\n{augment_effect(meta)}"
            parts = (
                label(i, 12, GOLD if i == 1 else MUTED, True),
                IconLabel(c, "augment", rec.augment_id, 30, border_color=color),
                label(meta.name, 13, TEXT, True, True),
                label(f"●  {RARITY_NAMES[meta.rarity]}", 12, color),
                label(f"{rec.smoothed_win_rate:.1%}", 15, CYAN, True),
            )
            for column, widget in enumerate(parts):
                widget.setToolTip(tip)
                self.top_rows.addWidget(widget, i, column, Qt.AlignVCenter)

    def _header(self, live):
        c = self.controller
        self.portrait.setVisible(not c.identity_unconfirmed)
        if c.identity_unconfirmed:
            self._identity = None
            self.name.setText("身份未确认")
            self.clock.setText("已暂停推荐")
            self.score.clear()
            return
        identity = (id(c.repo.bundle), c.hero_id)
        if self._identity != identity:
            self._identity = identity
            hero = display_hero(c.repo, c.hero_id)
            self.portrait.set_icon(c.hero_id)
            self.name.setText(hero.name if hero else f"英雄 {c.hero_id}")
        if live:
            minute, second = divmod(int(live.elapsed_seconds), 60)
            self.clock.setText(f"{minute:02}:{second:02}")
            self.clock.setToolTip(live.game_mode)
            left, right = (sum(p.kills for p in players) for players in ((live.player, *live.allies), live.enemies))
            self.score.setText(f"{left} : {right}")
            self.score.setToolTip("我方击杀 / 敌方击杀")
        else:
            offer = "海克斯四选一" if len(c.card_slots) == 4 else "海克斯三选一"
            self.clock.setText(offer if c.has_offer or c.phase == "Augment"
                               else "正在加载对局…" if c.is_loading else "等待对局数据")
            self.score.clear()
        self.quick_button.setText(f"快搜 · {len(c.picked_ids)}" if c.picked_ids else "快搜")

    def _end(self):
        c = self.controller
        self.headline.setText("模拟结算" if c.demo else "对局结束")
        self.result.setVisible(bool(c.last_record))
        if record := c.last_record:
            player = record.player
            hero = display_hero(c.repo, player.hero_id)
            name = hero.name if hero else f"英雄 {player.hero_id}"
            result = "胜利" if record.won else "失败"
            minutes, seconds = divmod(record.duration_seconds, 60)
            self.result.setText(
                f"{result} · {name} · {player.kills}/{player.deaths}/{player.assists} · {minutes:02}:{seconds:02}"
            )
        self.hint.setText(c.recording_disabled or (
            "可在战绩页手动写入本次演练。" if c.demo else "结算信息齐全后将自动保存，可在战绩页查看。"))

    def _teams(self, live):
        c = self.controller
        allies = (live.player, *live.allies)
        for side, (board, team) in enumerate(zip(self.boards, (allies, live.enemies))):
            self.team_titles[side].setText(f"{'敌方' if side else '我方'} {len(team)} 人")
            if board.count() != len(team):
                clear_layout(board)
                for index, player in enumerate(team):
                    board.addWidget(_PlayerRow(c, player, side == 0 and index == 0))
            else:
                for index, player in enumerate(team):
                    board.itemAt(index).widget().refresh(player)

    def _build_card(self, advice, augments):
        c = self.controller
        panel = card()
        layout = QVBoxLayout(panel)
        # 抽卡时把标题与技能收进提示，给候选、威胁和战况入口留足高度。
        compact = c.has_offer and len(advice.routes) > 1
        inset = 5 if compact else 7
        layout.setContentsMargins(9, inset, 9, inset)
        layout.setSpacing(4 if compact else 6)
        spells = " + ".join(advice.spell_combo.spell_names) if advice.spell_combo else ""
        if not compact:
            title = QHBoxLayout()
            title.addWidget(label("核心三件套", 13, GOLD, True))
            title.addStretch()
            if spells:
                title.addWidget(label(spells, 12, MUTED))
            layout.addLayout(title)
        if len(advice.routes) > 1:
            layout.addWidget(route_switcher(c, advice, compact=compact))
        path = QHBoxLayout()
        for iid in advice.core_items:
            group = QHBoxLayout()
            group.setSpacing(5)
            if iid in advice.blocked_items:
                state, color = "装备互斥", RED
            elif iid in advice.completed_items:
                state, color = "✓ 已完成", CYAN
            elif iid == advice.next_item:
                state, color = "下一件", GOLD
            else:
                state, color = "待合成", MUTED
            icon = IconLabel(c, "item", iid, 29 if compact else 33, border_color=color)
            group.addWidget(icon)
            chip = label(state, 12, color, True)
            chip.setToolTip(_item_name(c.repo, iid))
            group.addWidget(chip, 1)
            path.addLayout(group, 1)
        if not advice.core_items:
            path.addWidget(label("暂无核心出装统计", 12, MUTED))
        layout.addLayout(path)

        links = {ref.item_id for aid in augments for ref in c.repo.get_augment_items(advice.hero_id, aid)}
        options = [iid for iid in advice.optional_items if iid not in links]
        for name, color, items in (("针对出装", TEXT, options), ("海克斯联动", PURPLE, sorted(links))):
            if not items:
                continue
            row = QHBoxLayout()
            row.addWidget(label(name, 12, color, True))
            icons = QGridLayout()
            icons.setSpacing(4)
            for i, iid in enumerate(items):
                icon = IconLabel(c, "item", iid, 21 if compact else 24, border_color=color if iid in links else BORDER)
                reasons = [reason for reason in advice.reasons[2:] if reason.startswith(icon.toolTip())]
                if reasons:
                    icon.setToolTip("\n".join(reasons))
                icons.addWidget(icon, i // 8, i % 8)
            row.addLayout(icons)
            row.addStretch()
            layout.addLayout(row)
        heading = f"核心三件套    {spells}\n" if compact else ""
        panel.setToolTip(heading + "\n".join(advice.reasons[1:]))
        return panel
