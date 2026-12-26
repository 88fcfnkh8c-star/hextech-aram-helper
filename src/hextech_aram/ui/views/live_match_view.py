"""局内双方战况、敌方威胁及按购买进度更新的出装路线。"""

from math import ceil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from ..theme import (
    AMBER, BORDER, CYAN, GOLD, MUTED, PURPLE, RED, TEXT,
    IconLabel, badge, button, card, clear_layout, display_hero, label,
)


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
        self.name = label("", 13, CYAN if is_me else TEXT, True, True)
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
        self.controller = controller
        self._route = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        header = QHBoxLayout()
        header.addWidget(label("局内实时监控", 19, TEXT, True))
        self.clock = label("", 13, MUTED, True, True)
        self.score = label("", 15, GOLD, True)
        header.addWidget(self.clock)
        header.addWidget(self.score)
        header.addStretch()
        self.scenarios = QWidget()
        actions = QHBoxLayout(self.scenarios)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.mixed_button = button("混合")
        self.ap_button = button("重法术")
        self.tank_button = button("重坦")
        self.healing_button = button("高回复")
        for btn, scene in ((self.mixed_button, "mixed"), (self.ap_button, "ap"),
                           (self.tank_button, "tank"), (self.healing_button, "healing")):
            btn.clicked.connect(lambda checked=False, key=scene: controller.demo_live(key))
            actions.addWidget(btn)
        self.end_button = button("模拟结算", "accent")
        self.end_button.clicked.connect(lambda: controller.demo_end())
        actions.addWidget(self.end_button)
        header.addWidget(self.scenarios)
        root.addLayout(header)
        self.empty = card()
        prompt = QVBoxLayout(self.empty)
        prompt.setContentsMargins(18, 20, 18, 20)
        prompt.setSpacing(10)
        self.headline = label("", 19, GOLD, True)
        self.result = label("", 16, TEXT, True, True)
        self.hint = label("", 14, MUTED, wrap=True)
        self.history_button = button("前往个人战绩  →", "accent")
        self.history_button.clicked.connect(lambda: controller.navigate.emit(4))
        prompt.addWidget(self.headline)
        prompt.addWidget(self.result)
        prompt.addWidget(self.hint)
        prompt.addWidget(self.history_button, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.empty)
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        body.addWidget(self._threat_card())
        teams = QHBoxLayout()
        teams.setSpacing(8)
        self.boards = []
        for team, color in (("我方", CYAN), ("敌方", RED)):
            panel = card()
            col = QVBoxLayout(panel)
            col.setContentsMargins(10, 6, 10, 7)
            col.setSpacing(4)
            title = QHBoxLayout()
            title.addWidget(label(team, 15, color, True))
            title.addStretch()
            title.addWidget(label("悬停装备查看名称   ·   击杀 / 死亡 / 助攻", 12, MUTED))
            col.addLayout(title)
            members = QVBoxLayout()
            members.setSpacing(4)
            col.addLayout(members)
            col.addStretch()
            self.boards.append(members)
            teams.addWidget(panel, 1)
        body.addLayout(teams)
        self.route = QVBoxLayout()
        body.addLayout(self.route)
        root.addWidget(self.body)
        root.addStretch()
        controller.live_changed.connect(self.refresh)
        controller.mode_changed.connect(self.refresh)
        controller.phase_changed.connect(self.refresh)
        self.refresh()

    def _threat_card(self):
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 6, 12, 8)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.addWidget(label("敌方威胁", 15, GOLD, True))
        header.addSpacing(6)
        self.strategy = label("", 13, TEXT, wrap=True)
        header.addWidget(self.strategy, 1)
        layout.addLayout(header)
        row = QHBoxLayout()
        row.setSpacing(16)
        self.threat_bars = []
        self.counts = []
        for name, color in (("物理 AD", RED), ("法术 AP", PURPLE), ("坦度", AMBER), ("治疗回复", CYAN)):
            section = QVBoxLayout()
            section.setSpacing(3)
            title = QHBoxLayout()
            title.addWidget(label(name, 12, MUTED))
            title.addStretch()
            count = label("", 13, color, True)
            self.counts.append(count)
            title.addWidget(count)
            section.addLayout(title)
            bar = QProgressBar()
            bar.setFixedHeight(5)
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
        self.scenarios.setVisible(c.demo)
        self.end_button.setEnabled(bool(live))
        active = live is not None and advice is not None
        self.empty.setVisible(not active)
        self.body.setVisible(active)
        if not active:
            self.clock.clear()
            self.score.clear()
            self.result.hide()
            self.history_button.setVisible(c.phase == "EndOfGame")
            if c.phase == "EndOfGame":
                self.headline.setText("模拟结算" if c.demo else "对局结束")
                if record := c.last_record:
                    player = record.player
                    hero = display_hero(c.repo, player.hero_id)
                    name = hero.name if hero else f"英雄 {player.hero_id}"
                    result = "胜利" if record.won else "失败"
                    minutes, seconds = divmod(record.duration_seconds, 60)
                    self.result.setText(
                        f"{result}    ·    {name}    ·    {player.kills} / {player.deaths} / {player.assists}"
                        f"    ·    {minutes:02}:{seconds:02}"
                    )
                    self.result.show()
                self.hint.setText(c.recording_disabled or (
                    "可在个人战绩页写入模拟战绩，或点击上方场景开始下一轮。" if c.demo
                    else "结算信息齐全后将自动保存，可在个人战绩页查看。"))
            else:
                self.headline.setText("等待进入游戏")
                self.hint.setText("点击上方场景，演练不同敌方阵容下的出装选择。" if c.demo else
                                  "对局开始后，将自动显示双方战况、威胁分析与出装建议。")
            return
        allies = (live.player, *live.allies)
        mode = {"ARAM": "大乱斗", "KIWI": "海克斯大乱斗",
                "CLASSIC": "经典模式"}.get(live.game_mode, live.game_mode or "对局")
        minute, second = divmod(int(live.elapsed_seconds), 60)
        self.clock.setText(f"{mode}  {minute:02}:{second:02}")
        left, right = (sum(p.kills for p in players) for players in (allies, live.enemies))
        self.score.setText(f"我方 {left} : {right} 敌方")
        threat = advice.threats
        stats = (threat.physical, threat.magic, threat.frontline, threat.healing)
        total = len(live.enemies)
        for bar, number, count in zip(self.threat_bars, self.counts, stats):
            bar.setRange(0, total or 5)
            bar.setValue(count)
            number.setText(f"{count} / {total} 人" if total else "—")
        plans = ["补护甲", "补魔抗", "留意穿透与持续输出", "重伤限制回复"]
        plan = "    ·    ".join(s for s, n, limit in zip(plans, stats, (2, 2, 2, 1)) if n >= limit)
        self.strategy.setText(plan or ("按核心路线发育" if total else "等待敌方数据"))
        self.strategy.setToolTip(advice.threat_summary)
        for side, (board, team) in enumerate(zip(self.boards, (allies, live.enemies))):
            if board.count() != len(team):
                clear_layout(board)
                for index, player in enumerate(team):
                    board.addWidget(_PlayerRow(c, player, side == 0 and index == 0))
            else:
                for index, player in enumerate(team):
                    board.itemAt(index).widget().refresh(player)
        key = (id(c.repo.bundle), advice, live.player.augment_ids)
        if key != self._route:
            self._route = key
            clear_layout(self.route)
            self.route.addWidget(self._build_card(advice, live.player.augment_ids))

    def _build_card(self, advice, augments):
        c = self.controller
        panel = card()
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(12, 7, 12, 8)
        layout.setSpacing(14)
        core = QVBoxLayout()
        core.setSpacing(5)
        title = QHBoxLayout()
        title.addWidget(label("核心三件套", 15, GOLD, True))
        spells = advice.spell_combo
        combo = " + ".join(spells.spell_names) if spells else "暂无统计"
        skills = label(f"召唤师技能   {combo}", 12, MUTED, wrap=True)
        skills.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        title.addWidget(skills, 1)
        core.addLayout(title)
        path = QHBoxLayout()
        path.setSpacing(4)
        for iid in advice.core_items:
            group = QVBoxLayout()
            group.setSpacing(2)
            done = iid in advice.completed_items
            priority = iid == advice.next_item
            color = CYAN if done else GOLD if priority else MUTED
            state = "已完成" if done else "下一件" if priority else "待合成"
            icon = IconLabel(c, "item", iid, 33, border_color=color)
            group.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
            name = label(_item_name(c.repo, iid), 12, TEXT, True, True)
            name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            group.addWidget(name, 1)
            group.addWidget(badge(state, color), 0, Qt.AlignmentFlag.AlignHCenter)
            path.addLayout(group, 1)
        if not advice.core_items:
            path.addWidget(label("暂无核心出装统计", 13, MUTED))
        core.addLayout(path)
        links = []
        for aid in augments:
            aug = c.repo.get_augment(aid)
            refs = c.repo.get_augment_items(advice.hero_id, aid)
            if refs:
                name = aug.name if aug else f"海克斯 {aid}"
                links.append(f"{name} → " + "、".join(ref.name for ref in refs))
        detail = "；".join(links) or ("暂无专属联动装备" if augments else "本局尚未选择海克斯")
        core.addWidget(label(f"海克斯联动   {detail}", 12, PURPLE if links else MUTED, wrap=True))
        core.addStretch()
        layout.addLayout(core, 1)
        options = QVBoxLayout()
        options.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(label("针对出装", 15, GOLD, True))
        top.addStretch()
        icons = QGridLayout()
        icons.setSpacing(4)
        for i, iid in enumerate(advice.optional_items):
            icon = IconLabel(c, "item", iid, 24)
            icon.setToolTip(_item_name(c.repo, iid))
            icons.addWidget(icon, i // 7, i % 7)
        top.addLayout(icons)
        options.addLayout(top)
        # 前两条为威胁概览和核心进度，已在上方单独展示。
        reasons = advice.reasons[2:]
        if not reasons:
            names = "、".join(_item_name(c.repo, iid) for iid in advice.optional_items)
            reasons = (f"常用备选    {names}" if names else "暂无额外针对装建议",)
        options.addWidget(label("\n".join(reasons), 13, TEXT, wrap=True))
        options.addStretch()
        layout.addLayout(options, 1)
        return panel
