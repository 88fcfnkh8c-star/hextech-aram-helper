"""选人倒计时独立更新，只有阵容、策略或数据变化才重绘建议。"""

from math import ceil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from ...engine.build import first_core_items
from ...engine.recommender import hero_tier
from ..theme import (
    AMBER, BORDER, CORE_BUILD_SOURCE, CYAN, GOLD, MUTED, RARITY_COLORS, RED, ROLES, TEXT,
    TIER_COLORS, IconLabel, augment_effect, badge, card, clear_layout, display_hero, label, swap_badge,
)


class ChampSelectView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._displayed = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(7)
        header = QHBoxLayout()
        header.addWidget(label("英雄选择", 13, GOLD, True))
        header.addStretch()
        self.clock = label("", 12, CYAN, True)
        header.addWidget(self.clock)
        root.addLayout(header)
        self.content = QVBoxLayout()
        self.content.setSpacing(7)
        root.addLayout(self.content)
        root.addStretch()
        controller.select_changed.connect(self.refresh)
        controller.strategy_changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        c = self.controller
        state = c.champ_select
        self.clock.setText(
            f"可重随 {state.rerolls} 次  ·  剩余 {ceil(state.remaining_seconds)} 秒" if state else ""
        )
        lineup = (state.hero_id, state.ally_hero_ids, state.bench) if state else None
        key = (id(c.repo.bundle), c.repo.band, c.settings.strategy, lineup)
        if self._displayed == key:
            return
        self._displayed = key
        clear_layout(self.content)
        if state and state.hero_id:
            self.content.addWidget(self._hero_card(state.hero_id))
        else:
            self.content.addWidget(label("等待分配英雄", 15, MUTED, True))
        if state and c.champ_advice:
            self.content.addWidget(self._team_card(state, c.champ_advice))
            self.content.addWidget(self._bench_card(c.champ_advice))

    def _hero_card(self, hero_id):
        c = self.controller
        repo = c.repo
        stat = repo.get_hero(hero_id)
        hero = stat or display_hero(repo, hero_id)
        panel = card(highlight=True)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(7)
        row = QHBoxLayout()
        row.setSpacing(7)
        row.addWidget(IconLabel(c, "hero", hero_id, 48, border_color=GOLD))
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label(hero.name if hero else f"英雄 {hero_id}", 16, TEXT, True, True))
        names.addWidget(label(hero.title if hero else "暂无英雄资料", 11, MUTED, wrap=True))
        row.addLayout(names, 1)
        if stat:
            tier = hero_tier(stat.win_rate)
            row.addWidget(badge(tier, TIER_COLORS[tier]))
            metrics = QVBoxLayout()
            metrics.setSpacing(0)
            metrics.addWidget(label(f"{stat.win_rate:.1%}", 21, CYAN, True), 0, Qt.AlignRight)
            metrics.addWidget(label(f"登场率 {stat.pick_rate:.1%}", 11, MUTED), 0, Qt.AlignRight)
            row.addLayout(metrics)
        else:
            row.addWidget(label("暂无统计", 12, MUTED))
        layout.addLayout(row)
        build = QHBoxLayout()
        build.setSpacing(5)
        core = first_core_items(repo, hero_id)
        heading = label("核心三件套" if core else "暂无出装样本", 12, GOLD, True)
        heading.setToolTip(CORE_BUILD_SOURCE)
        build.addWidget(heading)
        for iid in core:
            icon = IconLabel(c, "item", iid, 30)
            icon.setToolTip(f"{icon.toolTip()}\n{CORE_BUILD_SOURCE}")
            build.addWidget(icon)
        spells = repo.get_hero_spells(hero_id)
        combo = " + ".join(spells[0].spell_names) if spells else "暂无技能样本"
        skills = label(combo, 12, TEXT, wrap=True)
        skills.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        skills.setToolTip("召唤师技能")
        build.addWidget(skills, 1)
        layout.addLayout(build)

        stats = repo.get_normal_hero_augments(hero_id)
        best = c.recommender.recommend_augments(
            hero_id, (e.augment_id for e in stats if e.games), strategy=c.settings.strategy,
        )[:3]
        if best:
            augments = QHBoxLayout()
            augments.setSpacing(4)
            for rec in best:
                meta = repo.get_augment(rec.augment_id)
                color = RARITY_COLORS[meta.rarity]
                chip = label(meta.name, wrap=True)
                chip.setAlignment(Qt.AlignCenter)
                chip.setStyleSheet(
                    f"color:{color}; border-radius:9px; background:#20{color[1:]};"
                    "font-size:12px; font-weight:600; padding:3px 4px;"
                )
                chip.setToolTip(f"优选海克斯 · 平滑胜率 {rec.smoothed_win_rate:.2%}\n"
                                f"{augment_effect(meta)}")
                augments.addWidget(chip, 1)
            layout.addLayout(augments)
        return panel

    def _team_card(self, state, advice):
        c = self.controller
        panel = card()
        row = QHBoxLayout(panel)
        row.setContentsMargins(8, 6, 8, 6)
        row.setSpacing(4)
        ids = [state.hero_id, *state.ally_hero_ids]
        for index, hid in enumerate((ids + [None] * 5)[:5]):
            icon = IconLabel(c, "hero", hid, 30, border_color=BORDER if index else CYAN)
            hero = display_hero(c.repo, hid) if hid else None
            if hero:
                role = " · ".join(ROLES[t] for t in hero.tags if t in ROLES)
                icon.setToolTip(("我 · " if not index else "") + f"{hero.name}  {role}")
            else:
                icon.setToolTip("等待选择")
            row.addWidget(icon)
        row.addStretch()
        gaps = QGridLayout()
        gaps.setSpacing(3)
        gap_columns = 2 if len(advice.weaknesses) == 3 else 1
        for i, reason in enumerate(advice.weaknesses):
            short = reason.split("，")[0].replace("过于", "过")
            chip = badge(short, AMBER)
            chip.setToolTip(reason)
            gaps.addWidget(chip, i // gap_columns, i % gap_columns, 1, 2 if i == 2 else 1, Qt.AlignRight)
        if not advice.weaknesses:
            gaps.addWidget(badge("阵容均衡", CYAN), 0, 0)
        row.addLayout(gaps)
        return panel

    def _bench_card(self, advice):
        c = self.controller
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 3)
        layout.setSpacing(0)
        title = QHBoxLayout()
        title.addWidget(label("候补池推荐", 13, GOLD, True))
        title.addStretch()
        title.addWidget(label("胜率  ·  相对当前英雄涨跌", 11, MUTED))
        layout.addLayout(title)
        if not advice.bench:
            layout.addWidget(label("候补池暂无可替换的英雄", 13, MUTED))
        for rec in advice.bench:
            row = QWidget()
            row.setMinimumHeight(47)
            row.setToolTip("\n".join(rec.reasons))
            layout.addWidget(row)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 3, 0, 3)
            line.setSpacing(5)
            hid = rec.target_hero_id
            hero = display_hero(c.repo, hid)
            tier_color = TIER_COLORS.get(rec.target_tier, MUTED)
            avatar = IconLabel(c, "hero", hid, 32, border_color=tier_color)
            avatar.setToolTip(row.toolTip())
            line.addWidget(avatar)
            line.addWidget(label(hero.name if hero else f"英雄 {hid}", 13, TEXT, True, True), 1)
            line.addWidget(badge(rec.target_tier or "—", tier_color))
            rate = rec.target_win_rate
            line.addWidget(label("—" if rate is None else f"{rate:.1%}", 14, TEXT, True))
            delta = rec.delta_win_rate
            color = MUTED if not delta else CYAN if delta > 0 else RED
            diff = label("—" if delta is None else f"{delta:+.1%}", 12, color, True)
            diff.setMinimumWidth(49)
            diff.setAlignment(Qt.AlignCenter)
            line.addWidget(diff)
            line.addWidget(swap_badge(rec))
        return panel
