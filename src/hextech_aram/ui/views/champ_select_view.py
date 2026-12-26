"""选人监控。倒计时独立刷新，阵容或分段变化时再重排候补。"""

from math import ceil

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ...engine.build import first_core_items
from ...engine.recommender import hero_tier
from ..theme import (
    AMBER, BORDER, CORE_BUILD_SOURCE, CYAN, GOLD, MUTED, RARITY_COLORS, RED, ROLES, TEXT,
    TIER_COLORS, IconLabel, badge, button, card, clear_layout, display_hero, label, swap_badge,
)


def _divider():
    line = QFrame()
    line.setFixedWidth(1)
    line.setStyleSheet(f"background: {BORDER}; border: none")
    return line


def _swap_reason(rec):
    """短板逐项合并成一行，完整分析保留在悬停提示中。"""
    actions = []
    for reason in rec.reasons:
        if reason.startswith(("改善阵容短板", "换人后需留意")):
            gap = reason.partition("「")[2].rstrip("」").split("，")[-1]
            actions.append(gap.replace("缺", "补", 1) if reason.startswith("改善") else f"留意{gap}")
    if actions:
        return "、".join(actions)
    if rec.delta_win_rate is None:
        return "暂无可比胜率"
    change = "更高" if rec.delta_win_rate > 0 else "更低" if rec.delta_win_rate < 0 else "相同"
    return f"阵容短板不变，胜率{change}"


class _Crest(QWidget):
    """待机纹章只使用矢量线条，离线和高分屏也能显示。"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(230, 140)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        glow = QRadialGradient(0, 0, 72)
        glow.setColorAt(0, QColor(10, 200, 185, 92))
        glow.setColorAt(1, QColor(10, 200, 185, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(), 72, 72)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for radius, color in ((60, BORDER), (44, GOLD)):
            painter.setPen(QColor(color))
            painter.drawEllipse(QPointF(), radius, radius)
        for _ in range(6):
            painter.setPen(QPen(QColor(GOLD), 1.5))
            painter.drawPolyline(QPolygonF([QPointF(-29, -50), QPointF(29, -50), QPointF(14, -24)]))
            painter.drawLine(0, -45, 0, -54)
            painter.setPen(QColor(CYAN))
            painter.drawLine(-15, -26, 15, -26)
            painter.drawEllipse(QPointF(0, -60), 2, 2)
            painter.rotate(60)
        for _ in range(2):
            painter.setPen(QColor(GOLD))
            painter.drawLine(67, 0, 110, 0)
            painter.setPen(QColor(BORDER))
            painter.drawLine(65, -6, 92, -6)
            painter.drawLine(65, 6, 92, 6)
            painter.rotate(180)
        painter.setPen(QPen(QColor(CYAN), 2))
        painter.setBrush(QColor(10, 200, 185, 110))
        painter.drawPolygon(QPolygonF([QPointF(0, -20), QPointF(13, 0), QPointF(0, 20), QPointF(-13, 0)]))
        painter.drawLine(0, -20, 0, 20)
        painter.end()


class ChampSelectView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._displayed = None
        self._compact = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(label("选人监控", 19, TEXT, True))
        self.clock = label("", 13, GOLD, True)
        header.addSpacing(4)
        header.addWidget(self.clock)
        header.addStretch()
        self.scenarios = QWidget()
        actions = QHBoxLayout(self.scenarios)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(label("演练阵容", 13, MUTED))
        self.mage_button = button("五法师")
        self.marksman_button = button("五射手")
        self.balanced_button = button("均衡阵容")
        for btn, mode in ((self.mage_button, "mage"), (self.marksman_button, "marksman"),
                          (self.balanced_button, "balanced")):
            btn.clicked.connect(lambda checked=False, key=mode: controller.demo_select(key))
            actions.addWidget(btn)
        header.addWidget(self.scenarios)
        root.addLayout(header)
        self.content = QVBoxLayout()
        self.content.setSpacing(8)
        root.addLayout(self.content)
        root.addStretch()
        controller.select_changed.connect(self.refresh)
        controller.mode_changed.connect(self.refresh)
        self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 以窗口宽度判断，避免滚动条出现或消失时触发重复重排。
        compact = self.window().width() < 920
        if compact != self._compact:
            self._compact = compact
            self.layout().setSpacing(6 if compact else 8)
            self.content.setSpacing(6 if compact else 8)
            self.refresh()

    def refresh(self):
        c = self.controller
        self.scenarios.setVisible(c.demo)
        state = c.champ_select
        self.clock.setText(
            f"剩余 {ceil(state.remaining_seconds)} 秒  ·  可重随 {state.rerolls} 次" if state else ""
        )
        lineup = (state.hero_id, state.ally_hero_ids, state.bench) if state else None
        key = (id(c.repo.bundle), c.repo.band, c.demo, lineup, self._compact)
        if self._displayed == key:
            return
        self._displayed = key
        clear_layout(self.content)
        if not state:
            self._standby()
            return
        if state.hero_id:
            self.content.addWidget(self._hero_card(state.hero_id))
        else:
            self.content.addWidget(label("等待分配英雄", 17, GOLD, True))
        if c.champ_advice:
            self.content.addWidget(self._team_card(state, c.champ_advice))
            self.content.addWidget(self._bench_card(c.champ_advice))

    def _standby(self):
        c = self.controller
        empty = card(highlight=True)
        row = QHBoxLayout(empty)
        row.setContentsMargins(20, 12, 20, 12)
        box = QVBoxLayout()
        box.setSpacing(12)
        box.addWidget(label("等待进入选人阶段", 19, GOLD, True))
        tip = ("点击右上方的演练阵容，比较不同组合的短板与换人建议。" if c.demo else
               "进入英雄联盟选人界面后，将自动分析当前英雄、己方阵容与候补池。")
        box.addWidget(label(tip, 14, TEXT, wrap=True))
        actions = QHBoxLayout()
        if not c.demo:
            start = button("演练选人", "accent")
            start.clicked.connect(lambda: c.set_demo(True))
            actions.addWidget(start)
        picker = button("海克斯三选一  →")
        picker.clicked.connect(lambda: c.navigate.emit(1))
        actions.addWidget(picker)
        actions.addStretch()
        box.addLayout(actions)
        row.addLayout(box, 1)
        row.addWidget(_Crest())
        self.content.addWidget(empty)

        # 待机期间展示真实统计，避免将推荐的英雄误认为已选阵容。
        preview = card()
        layout = QVBoxLayout(preview)
        layout.setContentsMargins(14, 10, 14, 14)
        layout.setSpacing(12)
        title = QHBoxLayout()
        heading = "当前样本胜率前五" if c.repo.using_fallback else "当前分段胜率前五"
        title.addWidget(label(heading, 16, GOLD, True))
        title.addStretch()
        more = button("查看英雄胜率榜  →")
        more.clicked.connect(lambda: c.navigate.emit(3))
        title.addWidget(more)
        layout.addLayout(title)
        leaders = QHBoxLayout()
        heroes = sorted(c.repo.list_heroes(), key=lambda h: h.win_rate, reverse=True)
        center = Qt.AlignmentFlag.AlignHCenter
        for rank, hero in enumerate(heroes[:5], 1):
            if rank > 1:
                leaders.addWidget(_divider())
            col = QVBoxLayout()
            col.setSpacing(4)
            tier = hero_tier(hero.win_rate)
            col.addWidget(IconLabel(c, "hero", hero.hero_id, 50, border_color=TIER_COLORS[tier]), 0, center)
            title = QHBoxLayout()
            title.setSpacing(4)
            name = label(hero.name, 13, TEXT, True, True)
            name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title.addWidget(name)
            title.addWidget(badge(tier, TIER_COLORS[tier]))
            col.addLayout(title)
            col.setAlignment(title, center)
            col.addWidget(label(f"{hero.win_rate:.2%}", 20, CYAN, True), 0, center)
            col.addWidget(label(f"登场率  {hero.pick_rate:.2%}", 12, MUTED), 0, center)
            leaders.addLayout(col, 1)
        layout.addLayout(leaders)
        self.content.addWidget(preview)

    def _hero_card(self, hero_id):
        c = self.controller
        repo = c.repo
        stat = repo.get_hero(hero_id)
        hero = stat or display_hero(repo, hero_id)
        panel = card(highlight=True)
        row = QHBoxLayout(panel)
        pad = 6 if self._compact else 9
        row.setContentsMargins(12, pad, 12, pad)
        row.setSpacing(10)
        identity = QVBoxLayout()
        identity.setSpacing(4)
        summary = QHBoxLayout()
        tier = hero_tier(stat.win_rate) if stat else None
        size = 40 if self._compact else 46
        summary.addWidget(IconLabel(c, "hero", hero_id, size, border_color=TIER_COLORS.get(tier, GOLD)))
        names = QVBoxLayout()
        names.setSpacing(1)
        names.addWidget(label(hero.name if hero else f"英雄 {hero_id}", 16, TEXT, True, True))
        names.addWidget(label(hero.title if hero else "暂无英雄资料", 12, MUTED, wrap=True))
        summary.addLayout(names, 1)
        if tier:
            summary.addWidget(badge(tier, TIER_COLORS[tier]))
        identity.addLayout(summary)
        if stat:
            stats = QHBoxLayout()
            for name, value, color in (("胜率", stat.win_rate, CYAN), ("登场率", stat.pick_rate, GOLD)):
                group = QVBoxLayout()
                group.setSpacing(0)
                group.addWidget(label(f"{value:.2%}", 20, color, True))
                group.addWidget(label(name, 12, MUTED))
                stats.addLayout(group)
            identity.addLayout(stats)
            identity.addWidget(label(f"排名  #{stat.rank}    ·    {stat.games:,} 场", 12, MUTED))
        else:
            identity.addWidget(label("当前分段暂无统计", 13, MUTED))
        row.addLayout(identity, 29)
        row.addWidget(_divider())
        build = QVBoxLayout()
        build.setSpacing(3)
        heading = QHBoxLayout()
        heading.addWidget(label("核心三件套", 15, GOLD, True))
        heading.addStretch()
        build.addLayout(heading)
        core = first_core_items(repo, hero_id)
        if core:
            source = label("优先前 5%" if self._compact else "优先前 5% · 样本不足时用全体", 12, MUTED)
            source.setToolTip(CORE_BUILD_SOURCE)
            heading.addWidget(source)
            items = QHBoxLayout()
            items.setSpacing(4)
            for iid in core:
                item = repo.get_item(iid)
                col = QVBoxLayout()
                col.setSpacing(2)
                col.addWidget(IconLabel(c, "item", iid, 28 if self._compact else 32), 0, Qt.AlignmentFlag.AlignHCenter)
                name = label(item.name if item else str(iid), 12, TEXT, wrap=True)
                name.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                col.addWidget(name, 1)
                items.addLayout(col, 1)
            build.addLayout(items)
        else:
            build.addWidget(label("暂无成套出装数据", 13, MUTED))
        spells = repo.get_hero_spells(hero_id)
        combo = " + ".join(spells[0].spell_names) if spells else "暂无统计"
        build.addWidget(label(f"召唤师技能   {combo}", 12, TEXT, wrap=True))
        row.addLayout(build, 38)
        row.addWidget(_divider())
        popular = QVBoxLayout()
        popular.setSpacing(4)
        title = QHBoxLayout()
        title.addWidget(label("热门海克斯", 15, GOLD, True))
        title.addStretch()
        title.addWidget(label("胜率", 12, MUTED))
        popular.addLayout(title)
        augments = repo.get_hero_augments(hero_id)[:3]
        if not augments:
            popular.addWidget(label("暂无海克斯数据", 13, MUTED))
        for entry in augments:
            aug = repo.get_augment(entry.augment_id)
            if not aug:
                continue
            line = QHBoxLayout()
            size = 24 if self._compact else 26
            line.addWidget(IconLabel(c, "augment", entry.augment_id, size, border_color=RARITY_COLORS[aug.rarity]))
            name = label(aug.name, 13, RARITY_COLORS[aug.rarity], True, True)
            name.setToolTip(f"{entry.games:,} 场   ·   {aug.summary or aug.description}")
            line.addWidget(name, 1)
            line.addWidget(label(f"{entry.win_rate:.2%}", 13, TEXT, True))
            popular.addLayout(line)
        row.addLayout(popular, 31)
        return panel

    def _team_card(self, state, advice):
        c = self.controller
        panel = card()
        layout = QVBoxLayout(panel)
        pad = 6 if self._compact else 8
        layout.setContentsMargins(12, pad, 12, pad)
        layout.setSpacing(4 if self._compact else 6)
        header = QHBoxLayout()
        header.addWidget(label("己方阵容", 15, GOLD, True))
        header.addSpacing(4)
        roles = [f"{ROLES[role]} {n}" for role, n in advice.composition.items() if n]
        header.addWidget(label("   ".join(roles), 12, MUTED, wrap=True), 1)
        if advice.weaknesses:
            header.addWidget(badge("  ·  ".join(advice.weaknesses), AMBER))
        else:
            header.addWidget(badge("暂无明显短板", CYAN))
        layout.addLayout(header)
        team = QHBoxLayout()
        ids = [state.hero_id, *state.ally_hero_ids]
        for index, hid in enumerate((ids + [None] * 5)[:5]):
            member = QHBoxLayout()
            member.setSpacing(5)
            if hid:
                hero = display_hero(c.repo, hid)
                member.addWidget(IconLabel(c, "hero", hid, 32, border_color=BORDER if index else CYAN))
                lines = QVBoxLayout()
                lines.setSpacing(0)
                name = hero.name if hero else f"英雄 {hid}"
                lines.addWidget(label(name, 13, CYAN if not index else TEXT, True, True))
                tags = "·".join(ROLES[t] for t in hero.tags if t in ROLES) if hero else ""
                lines.addWidget(label(("我 · " if not index else "") + tags, 11, MUTED, wrap=True))
                member.addLayout(lines, 1)
            else:
                member.addWidget(label("等待选择", 13, MUTED))
            team.addLayout(member, 1)
        layout.addLayout(team)
        return panel

    def _bench_card(self, advice):
        c = self.controller
        panel = card()
        layout = QVBoxLayout(panel)
        pad = 6 if self._compact else 9
        layout.setContentsMargins(12, pad, 12, pad)
        layout.setSpacing(4 if self._compact else 6)
        title = QHBoxLayout()
        title.addWidget(label("候补池推荐", 15, GOLD, True))
        title.addSpacing(4)
        title.addWidget(label("综合胜率与阵容短板排序", 12, MUTED))
        title.addStretch()
        picker = button("海克斯三选一  →")
        picker.clicked.connect(self._open_picker)
        title.addWidget(picker)
        layout.addLayout(title)
        if not advice.bench:
            layout.addWidget(label("候补池暂无可替换的英雄", 14, MUTED))
            return panel
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3 if self._compact else 7)
        for col, weight in enumerate((17, 9, 12, 13, 49), 2):
            grid.setColumnStretch(col, weight)
        for col, name in enumerate(("序", "", "英雄", "梯队", "胜率", "胜率差", "推荐理由", "换人建议")):
            heading = label(name, 12, MUTED)
            if col == 5:
                heading.setToolTip("相对当前英雄的胜率差，单位为百分点")
            grid.addWidget(heading, 0, col)
        for rank, rec in enumerate(advice.bench, 1):
            hid = rec.target_hero_id
            hero = display_hero(c.repo, hid)
            grid.addWidget(label(f"{rank:02d}", 13, GOLD if rank <= 3 else MUTED, True), rank, 0)
            tier_color = TIER_COLORS.get(rec.target_tier, MUTED)
            grid.addWidget(IconLabel(c, "hero", hid, 24 if self._compact else 30, border_color=tier_color), rank, 1)
            grid.addWidget(label(hero.name if hero else f"英雄 {hid}", 13, TEXT, True), rank, 2)
            grid.addWidget(badge(rec.target_tier or "—", tier_color), rank, 3)
            rate = rec.target_win_rate
            grid.addWidget(label("—" if rate is None else f"{rate:.2%}", 13), rank, 4)
            delta = rec.delta_win_rate
            color = MUTED if not delta else CYAN if delta > 0 else RED
            grid.addWidget(label("—" if delta is None else f"{delta * 100:+.2f}", 13, color, True), rank, 5)
            why = label(_swap_reason(rec), 12, TEXT, wrap=True)
            why.setToolTip("\n".join(rec.reasons))
            grid.addWidget(why, rank, 6)
            grid.addWidget(swap_badge(rec), rank, 7)
        layout.addLayout(grid)
        return panel

    def _open_picker(self):
        c = self.controller
        if c.champ_select and c.champ_select.hero_id:
            c.set_hero(c.champ_select.hero_id)
        c.navigate.emit(1)
