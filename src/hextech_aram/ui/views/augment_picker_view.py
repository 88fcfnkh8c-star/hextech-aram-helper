"""三选一与手动快搜。输入框按游戏卡位排列，推荐卡按所选策略排序。"""

from PySide6.QtCore import QSignalBlocker, QStringListModel, Qt
from PySide6.QtWidgets import (
    QBoxLayout, QComboBox, QCompleter, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ...models import AugmentRecommendation
from ...ocr.augment_matcher import normalize_text
from ..theme import (
    AMBER, BORDER, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, RED, TEXT, TIER_COLORS,
    IconLabel, augment_effect, badge, button, card, clear_layout, display_hero, label,
)


_RIBBONS = {
    "prismatic": ("#8565F6", "#D197FF", "#FFC6E7", "#81F6FF", "#6681ED"),
    "gold": ("#A9712E", "#E9AE53", "#FFF2BB", "#FFE08D", "#C68B3F"),
    "silver": ("#576D94", "#A6C6E4", "#EFF8FF", "#B5CEEF", "#7086A2"),
}


def _ribbon(rarity):
    colors = _RIBBONS.get(rarity, _RIBBONS["silver"])
    stops = ", ".join(f"stop:{i / 4} {color}" for i, color in enumerate(colors))
    stripe = QFrame()
    stripe.setFixedWidth(3)
    stripe.setStyleSheet(
        f"border: none; border-radius: 2px; background: qlineargradient(x1:0,y1:0,x2:0,y2:1,{stops});"
    )
    return stripe


class _AugmentInput(QLineEdit):
    """保留匹配器的模糊排序，避免 QCompleter 再按前缀过滤一次。"""

    def __init__(self, controller, slot):
        super().__init__()
        self.controller = controller
        self.setPlaceholderText(f"{slot}    搜索海克斯名称")
        self.setClearButtonEnabled(True)
        self.options = QStringListModel(self)
        choices = QCompleter(self.options, self)
        choices.setFilterMode(Qt.MatchFlag.MatchContains)
        choices.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.setCompleter(choices)
        self.textEdited.connect(self._suggest)

    def _suggest(self, text):
        choices = self.controller.matcher.search(text)
        self.options.setStringList([a.name for a in choices])

    def augment_id(self):
        # 只有完整名称可直接参与推荐，半个词或错别字需先选中补全结果。
        query = self.text().strip()
        matches = self.controller.matcher.search(query, 2)
        if matches:
            if matches[0].name == query:
                return matches[0].augment_id
            key = normalize_text(query)
            if key == normalize_text(matches[0].name) and (
                len(matches) == 1 or normalize_text(matches[1].name) != key
            ):
                return matches[0].augment_id
        return None


class AugmentPickerView(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._editing = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        self._wide = False
        self.quick = card()
        self.quick.hide()
        root.addWidget(self.quick)
        editor = QVBoxLayout(self.quick)
        editor.setSpacing(5)
        editor.setContentsMargins(10, 8, 10, 8)
        controls = QHBoxLayout()
        self.hero_combo = QComboBox()
        self.hero_combo.setEditable(True)
        self.hero_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.hero_combo.setMinimumWidth(150)
        self.hero_combo.setMaximumWidth(280)
        self.hero_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.hero_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.hero_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.hero_combo.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.hero_combo.currentIndexChanged.connect(self._choose_hero)
        # 回车时 QComboBox 会先结束编辑、再激活补全项。等激活结束后再还原显示名称。
        self.hero_combo.lineEdit().editingFinished.connect(self._restore_hero, Qt.ConnectionType.QueuedConnection)
        controls.addWidget(self.hero_combo, 2)
        self.baseline = label("", 13, CYAN, True)
        controls.addWidget(self.baseline)
        editor.addLayout(controls)

        self.inputs = [_AugmentInput(controller, slot) for slot in ("左", "中", "右")]
        for field in self.inputs:
            editor.addWidget(field)
            field.textChanged.connect(self._manual)

        picked = QHBoxLayout()
        self.picked_title = label("", 13, GOLD, True)
        picked.addWidget(self.picked_title)
        picked.addStretch()
        self.clear_button = button("清空")
        self.clear_button.clicked.connect(controller.clear_picks)
        picked.addWidget(self.clear_button)
        editor.addLayout(picked)
        self.picked_layout = QGridLayout()
        editor.addLayout(self.picked_layout)

        self.cards = QBoxLayout(QBoxLayout.TopToBottom)
        self.cards.setSpacing(6)
        self.confirm_buttons: list[QPushButton] = []
        root.addLayout(self.cards)

        self.draw_panel = QWidget()
        draw = QHBoxLayout(self.draw_panel)
        draw.setContentsMargins(0, 0, 0, 0)
        draw.addWidget(label("海克斯三选一", 13, GOLD, True))
        draw.addStretch()
        self.rarity_combo = QComboBox()
        self.rarity_combo.addItem("全部稀有度", None)
        for key in ("prismatic", "gold", "silver"):
            self.rarity_combo.addItem(RARITY_NAMES[key], key)
        self.draw_button = button("重新抽取")
        self.draw_button.clicked.connect(lambda: controller.demo_draw(self.rarity_combo.currentData()))
        draw.addWidget(self.rarity_combo)
        draw.addWidget(self.draw_button)
        root.addWidget(self.draw_panel)
        controller.phase_changed.connect(self._show_draw)
        controller.mode_changed.connect(self._show_draw)
        controller.live_changed.connect(self._show_draw)
        controller.band_changed.connect(self._load_heroes)
        controller.data_changed.connect(self._load_heroes)
        controller.data_changed.connect(self._show_picks)
        controller.hero_changed.connect(self._restore_hero)
        controller.recommendations_changed.connect(self._show_cards)
        controller.picks_changed.connect(self._show_picks)
        self._load_heroes()
        self._show_draw()
        self._show_picks()
        self._show_cards()

    def set_wide(self, wide):
        if self._wide != wide:
            self._wide = wide
            self.cards.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
            self._show_cards()

    def _show_draw(self):
        c = self.controller
        self.draw_panel.setVisible(c.demo and c.phase == "Augment")
        self.hero_combo.setEnabled(c.live_match is None and not c.identity_unconfirmed)
        if c.identity_unconfirmed or self.hero_combo.currentIndex() < 0:
            self._restore_hero()

    def _load_heroes(self):
        repo = self.controller.repo
        with QSignalBlocker(self.hero_combo):
            self.hero_combo.clear()
            for hero in repo.list_heroes():
                self.hero_combo.addItem(f"{hero.name} · {hero.title}   {hero.en_key}", hero.hero_id)
            # Data Dragon 中文元数据将称号放在 name，英雄名放在 title。
            for hid, info in repo.list_champions().items():
                if not repo.get_hero(hid):
                    self.hero_combo.addItem(f"{info.title} · {info.name}   {info.en_key}", hid)
        self._restore_hero()

    def _restore_hero(self):
        c = self.controller
        with QSignalBlocker(self.hero_combo):
            if c.identity_unconfirmed:
                self.hero_combo.setCurrentIndex(-1)
                self.hero_combo.setEditText("身份未确认")
                self.hero_combo.setToolTip(c.connection_text)
                self.baseline.setText("已暂停推荐")
                return
            self.hero_combo.setCurrentIndex(self.hero_combo.findData(c.hero_id))
            self.hero_combo.setToolTip(self.hero_combo.currentData(Qt.ItemDataRole.DisplayRole) or "")
            # 列表保留中文称号和英文名供检索，选中后只显示英雄名称。
            current = display_hero(c.repo, c.hero_id)
            self.hero_combo.setEditText(current.name if current else "")
            self.hero_combo.lineEdit().setCursorPosition(0)
        hero = c.repo.get_hero(c.hero_id)
        self.baseline.setText(f"基准胜率   {hero.win_rate:.2%}" if hero else "本分段暂无该英雄样本")

    def _choose_hero(self):
        if hid := self.hero_combo.currentData():
            self.controller.set_hero(hid)

    def _manual(self):
        slots = tuple(field.augment_id() for field in self.inputs)
        if slots != self.controller.card_slots:
            self._editing = True
            try:
                self.controller.set_candidates(slots)
            finally:
                self._editing = False

    def _show_cards(self):
        c = self.controller
        if not self._editing:
            for field, aid in zip(self.inputs, c.card_slots):
                meta = c.repo.get_augment(aid) if aid else None
                with QSignalBlocker(field):
                    field.setText(meta.name if meta else "")
        clear_layout(self.cards)
        self.confirm_buttons.clear()
        for rec in c.recommendations:
            self.cards.addWidget(self._choice(rec), 1)

    def _choice(self, rec: AugmentRecommendation):
        c = self.controller
        meta = c.repo.get_augment(rec.augment_id)
        slot = "左中右"[c.card_slots.index(rec.augment_id)]
        preferred = rec.action_label == "首选"
        action, color = {
            "首选": ("★ 首选", GOLD),
            "可选": ("可选", CYAN),
            "建议重随": ("↻ 重随", RED),
        }.get(rec.action_label, ("未评级", MUTED))
        panel = card(preferred)
        panel.setMinimumHeight(112 if self._wide else 74)
        detail = "\n".join(rec.reasons)
        if meta:
            detail += "\n" + augment_effect(meta)
        panel.setToolTip(detail)
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(5, 6, 8, 6)
        layout.setSpacing(7)
        layout.addWidget(_ribbon(meta.rarity if meta else None))
        icon = IconLabel(c, "augment", rec.augment_id, 32,
                         border_color=RARITY_COLORS[meta.rarity] if meta else BORDER)
        icon.setToolTip(detail)
        if not self._wide:
            layout.addWidget(icon)
        body = QVBoxLayout()
        body.setSpacing(3)
        layout.addLayout(body, 1)
        title = QHBoxLayout()
        title.setSpacing(5)
        if self._wide:
            title.addWidget(icon)
        title.addWidget(label(slot, 12, MUTED, True))
        name = meta.name if meta else f"海克斯 {rec.augment_id}"
        title.addWidget(label(name, 13, TEXT, True, True), 1)
        body.addLayout(title)
        metrics = QHBoxLayout()
        metrics.setSpacing(5)
        value = f"{rec.smoothed_win_rate:.1%}" if rec.games else "—"
        rate = label(value, 20, GOLD if preferred else TEXT, True)
        rate.setToolTip(f"平滑胜率 · {rec.games:,} 场\n{detail}")
        metrics.addWidget(rate)
        if rec.games:
            delta = label(f"ΔWR {rec.delta_win_rate:+.1%}", 12, CYAN if rec.delta_win_rate >= 0 else RED, True)
            metrics.addWidget(delta)
            metrics.addWidget(badge(rec.tier, TIER_COLORS[rec.tier]))
        metrics.addStretch()
        body.addLayout(metrics)
        if self._wide:
            actions = QHBoxLayout()
            body.addLayout(actions)
        else:
            actions = title
        tag = badge(action, color)
        tag.setToolTip(detail)
        actions.addWidget(tag)
        extra = actions if self._wide else metrics
        if rec.linked_items:
            item = rec.linked_items[0]
            extra.addWidget(label("联动", 11, GOLD))
            linked = IconLabel(c, "item", item.item_id, 20, border_color=GOLD)
            linked.setToolTip("联动装备 · " + "、".join(i.name for i in rec.linked_items))
            extra.addWidget(linked)
        elif rec.low_sample:
            extra.addWidget(label("低样本" if rec.games else "无样本", 11, AMBER))
        if self._wide:
            actions.addStretch()
        confirm = button("已选", "primary" if preferred else "")
        confirm.setStyleSheet("padding:1px 6px; font-size:12px;")
        confirm.setToolTip(f"确认选择「{name}」，同步更新本局出装")
        confirm.clicked.connect(lambda: c.confirm_pick(rec.augment_id))
        self.confirm_buttons.append(confirm)
        actions.addWidget(confirm)
        return panel

    def _show_picks(self):
        c = self.controller
        clear_layout(self.picked_layout)
        self.picked_title.setText(f"本局已选海克斯  ·  {len(c.picked_ids)}")
        self.clear_button.setEnabled(bool(c.picked_ids))
        for i, aid in enumerate(c.picked_ids):
            meta = c.repo.get_augment(aid)
            name = meta.name if meta else f"海克斯 {aid}"
            chip = button(f"{name}  ×")
            chip.setStyleSheet("padding:1px 5px; font-size:12px;")
            chip.setToolTip(f"移除「{name}」")
            chip.clicked.connect(lambda checked=False, ident=aid: c.remove_pick(ident))
            self.picked_layout.addWidget(chip, i // 2, i % 2)
