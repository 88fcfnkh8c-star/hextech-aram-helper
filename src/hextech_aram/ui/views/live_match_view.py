"""局内条、三选一与按装备进度刷新的对策。展开战况时才渲染双方装备。"""

from math import ceil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QGridLayout, QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from ...models import LiveMatchState, LivePlayerState
from ..theme import (
    AMBER, BORDER, CYAN, GOLD, MUTED, PURPLE, RARITY_COLORS, RARITY_NAMES, RED, TEXT,
    IconLabel, augment_effect, button, card, clear_layout, display_hero, label,
)
from .augment_picker_view import AugmentPickerView


def _item_name(repo, iid):
    item = repo.get_item(iid)
    return item.name if item else f"装备 {iid}"


class _PlayerRow(QWidget):
    """轮询只更新读数，购买新装备或换人时才会请求图标。"""

    def __init__(self, controller, player, is_me):
        super().__init__()
        self.controller = controller
        self._items = None
        self._hero = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        self.portrait = IconLabel(controller, "hero", player.hero_id, 30, border_color=CYAN if is_me else None)
        row.addWidget(self.portrait)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        self.name = label("", 12, CYAN if is_me else TEXT, True, True)
        self.level = label("", 11, MUTED)
        identity.addWidget(self.name)
        identity.addWidget(self.level)
        row.addLayout(identity, 2)
        self.inventory = QGridLayout()
        self.inventory.setSpacing(1)
        self.inventory.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(self.inventory, 3)
        stats = QVBoxLayout()
        stats.setSpacing(0)
        self.kda = label("", 12, TEXT, True)
        self.kda.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        stats.addWidget(self.kda)
        self.status = label("", 11, MUTED, True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        stats.addWidget(self.status)
        row.addLayout(stats)
        self.is_me = is_me
        self.refresh(player)

    def refresh(self, player):
        c = self.controller
        version = id(c.repo.bundle)
        hid = player.hero_id
        if self._hero != (version, hid):
            if self._hero:
                self.portrait.set_icon(hid)
            self._hero = (version, hid)
            hero = display_hero(c.repo, hid)
            self.name.setText(hero.name if hero else "未知英雄")
            self.name.setToolTip(player.summoner_name)
        self.level.setText(("我  ·  " if self.is_me else "") + f"{player.level} 级")
        self.kda.setText(f"{player.kills}/{player.deaths}/{player.assists}")
        self.kda.setMinimumWidth(max(60, self.kda.sizeHint().width()))
        remaining = ceil(player.respawn_timer)
        status = (f"复活 {remaining} 秒" if remaining else "阵亡") if player.is_dead else "存活"
        if self.status.text() != status:
            self.status.setText(status)
            color = RED if player.is_dead else CYAN
            self.status.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: bold")
        if self._items == (version, player.item_ids):
            return
        self._items = (version, player.item_ids)
        clear_layout(self.inventory)
        names = [_item_name(c.repo, iid) for iid in player.item_ids]
        self.setToolTip("  ·  ".join(names))
        for i, (iid, name) in enumerate(zip(player.item_ids, names)):
            icon = IconLabel(c, "item", iid, 18 if len(names) >= 6 else 21)
            icon.setToolTip(name)
            self.inventory.addWidget(icon, i // 7, i % 7)
        if not names:
            self.inventory.addWidget(label("暂无装备", 12, MUTED), 0, 0)



class LiveMatchView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = c = controller
        self._route = self._identity = self._top_key = None
        root = QVBoxLayout(self)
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
        self.teams = QWidget()
        self.columns = QBoxLayout(QBoxLayout.TopToBottom, self.teams)
        self.columns.setContentsMargins(0, 0, 0, 0)
        for name, color in (("我方", CYAN), ("敌方", RED)):
            panel = card()
            col = QVBoxLayout(panel)
            col.setContentsMargins(8, 7, 8, 7)
            title = QHBoxLayout()
            title.addWidget(label(name, 13, color, True))
            title.addStretch()
            title.addWidget(label("击杀 / 死亡 / 助攻", 11, MUTED))
            col.addLayout(title)
            members = QVBoxLayout()
            members.setSpacing(5)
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
        ended = c.phase == "EndOfGame" and not c.candidate_ids
        self.summary.setVisible(ended)
        self.header.setVisible(not ended)
        self.picker_view.setVisible(not ended)
        self.team_button.setVisible(bool(live))
        self.teams.setVisible(bool(live) and self.team_button.isChecked())
        self.threat.setVisible(bool(live))
        self._show_top_augments()
        if ended:
            self._end()
        elif c.phase in ("GameStart", "InProgress", "Augment") or c.candidate_ids:
            self._header(live)
            # 选人后直接演练三选一时尚无实战快照，仅展示该英雄的出装。
            if advice is None and (c.phase == "Augment" or c.candidate_ids):
                player = LivePlayerState(c.hero_id, augment_ids=c.picked_ids)
                advice = c.recommender.recommend_live_build(LiveMatchState(player))
        key = (id(c.repo.bundle), advice, c.picked_ids)
        if key != self._route:
            self._route = key
            clear_layout(self.route)
            if advice:
                self.route.addWidget(self._build_card(advice, c.picked_ids))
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
        if self.team_button.isChecked():
            self._teams(live)

    def _show_top_augments(self):
        c = self.controller
        if c.candidate_ids or not c.live_match or c.phase == "EndOfGame":
            self.top_augments.hide()
            return

        # 战况轮询时复用四行，仅在影响推荐的输入变化时重排。
        key = (id(c.repo.bundle), c.repo.band, c.settings.strategy, c.hero_id, c.picked_ids)
        if key == self._top_key:
            self.top_augments.setVisible(bool(self.top_rows.count()))
            return
        self._top_key = key
        clear_layout(self.top_rows)
        stats = c.repo.get_hero_augments(c.hero_id)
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
            self.clock.setText("海克斯三选一" if c.candidate_ids or c.phase == "Augment" else "等待对局数据")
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
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(6)
        title = QHBoxLayout()
        title.addWidget(label("核心三件套", 13, GOLD, True))
        title.addStretch()
        if advice.spell_combo:
            title.addWidget(label(" + ".join(advice.spell_combo.spell_names), 12, MUTED))
        layout.addLayout(title)
        path = QHBoxLayout()
        for iid in advice.core_items:
            group = QHBoxLayout()
            group.setSpacing(5)
            done = iid in advice.completed_items
            priority = iid == advice.next_item
            color = CYAN if done else GOLD if priority else MUTED
            state = "✓ 已完成" if done else "下一件" if priority else "待合成"
            icon = IconLabel(c, "item", iid, 33, border_color=color)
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
                icon = IconLabel(c, "item", iid, 24, border_color=color if iid in links else BORDER)
                reasons = [reason for reason in advice.reasons[2:] if reason.startswith(icon.toolTip())]
                if reasons:
                    icon.setToolTip("\n".join(reasons))
                icons.addWidget(icon, i // 8, i % 8)
            row.addLayout(icons)
            row.addStretch()
            layout.addLayout(row)
        panel.setToolTip("\n".join(advice.reasons[1:]))
        return panel
