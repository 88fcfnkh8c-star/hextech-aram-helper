"""海克斯推荐与手动快搜。输入框按游戏卡位排列，推荐卡按所选策略排序。"""

from PySide6.QtCore import QSignalBlocker, QStringListModel, Qt
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
    QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ...engine.recommender import all_reroll, reroll_hint_text
from ...models import AugmentRecommendation
from ...ocr.augment_matcher import AugmentMatch, normalize_text
from ..augment_copy import NO_SAMPLE, action_icon, action_key, card_stats, confirm_text, slot_label, tier_text
from ..cute_icons import cute_icon_label
from ..theme import (
    BORDER, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, RED, TEXT, TIER_COLORS, IconLabel,
    augment_badge, augment_comment, augment_effect, badge, button, card, clear_layout, display_hero,
    label, mystery_card, reroll_banner,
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

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setClearButtonEnabled(True)
        self.options = QStringListModel(self)
        choices = QCompleter(self.options, self)
        choices.setFilterMode(Qt.MatchFlag.MatchContains)
        choices.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.setCompleter(choices)
        self.textEdited.connect(self._suggest)

    def _suggest(self, text):
        choices = self.controller.matcher.search(
            text, include_event_choices=len(self.controller.candidate_slots) == 4,
        )
        self.options.setStringList([a.name for a in choices])

    def augment_id(self):
        # 只有完整名称可直接参与推荐，半个词或错别字需先选中补全结果。
        query = self.text().strip()
        matches = self.controller.matcher.search(
            query, 2, include_event_choices=len(self.controller.candidate_slots) == 4,
        )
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
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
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

        self._fields = [_AugmentInput(controller) for _ in range(4)]
        for field in self._fields:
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

        self.reroll_hint = reroll_banner()
        root.addWidget(self.reroll_hint)
        self.cards = QGridLayout()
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
        self.draw_button = button("再抽一轮")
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

    @property
    def inputs(self):
        return self._fields[:len(self.controller.candidate_slots)]

    def _manual(self):
        c = self.controller
        texts = tuple(field.text() for field in self.inputs)
        slots = []
        for field, previous, text in zip(self.inputs, c.candidate_slots, texts):
            if text == previous.name:
                slots.append(previous)
            elif aid := field.augment_id():
                slots.append(AugmentMatch(c.repo.get_augment(aid), 1.))
            else:
                slots.append(AugmentMatch())
        c.set_candidate_matches(slots, origin="manual", texts=texts)

    def _show_cards(self):
        c = self.controller
        total = len(c.candidate_slots)
        for i, field in enumerate(self._fields):
            field.setVisible(i < total)
            field.setPlaceholderText(f"{slot_label(i, total)}    搜索海克斯名称")
            text = c.candidate_texts[i] if i < total else ""
            if field.text() != text:
                with QSignalBlocker(field):
                    field.setText(text)
        clear_layout(self.cards)
        self.confirm_buttons.clear()
        self.reroll_hint.setText(reroll_hint_text(total))
        self.reroll_hint.setVisible(len(c.recommendations) == total and all_reroll(c.recommendations))
        # 从局内切回选卡时，战况和出装仍在下方。窄窗把点评并入胜率行。
        compact = c.live_match is not None and not self._wide
        gap = 3 if compact else 6
        self.layout().setSpacing(gap)
        self.cards.setSpacing(gap)
        panels = [self._choice(rec, compact) for rec in c.recommendations]
        panels.extend(mystery_card(slot_label(i, total), match.name)
                      for i, match in enumerate(c.candidate_slots) if match.known_untracked)
        # 宽窗四卡用两行两列，避免把胜率、涨幅和评级挤出可见区。
        columns = (2 if total == 4 else 3) if self._wide else 1
        for i, panel in enumerate(panels):
            self.cards.addWidget(panel, i // columns, i % columns)

    def _choice(self, rec: AugmentRecommendation, compact: bool):
        c = self.controller
        meta = c.repo.get_augment(rec.augment_id)
        slot = slot_label(c.card_slots.index(rec.augment_id), len(c.card_slots))
        preferred = action_key(rec) == "首选"
        panel = card(preferred)
        detail = "\n".join(rec.reasons)
        if meta:
            detail += "\n" + augment_effect(meta)
        panel.setToolTip(detail)
        layout = QHBoxLayout(panel)
        inset = 2 if compact else 4
        layout.setContentsMargins(5, inset, 7, inset)
        layout.setSpacing(4 if compact else 6)
        layout.addWidget(_ribbon(meta.rarity if meta else None))
        icon = IconLabel(c, "augment", rec.augment_id, 24 if compact else 32,
                         border_color=RARITY_COLORS[meta.rarity] if meta else BORDER)
        icon.setToolTip(detail)
        body = QVBoxLayout()
        body.setSpacing(3 if self._wide else 1)
        title = QHBoxLayout()
        title.setSpacing(4)
        (title if self._wide or compact else layout).addWidget(icon)
        layout.addLayout(body, 1)
        title.addWidget(label(slot, 12, MUTED, True))
        name = meta.name if meta else f"海克斯 {rec.augment_id}"
        title.addWidget(label(name, 13, TEXT, True, True), 1)
        body.addLayout(title)
        metrics = QHBoxLayout()
        metrics.setSpacing(5)
        if stats := card_stats(rec):
            rate = label(stats.rate_text, 16 if compact else 20, GOLD if preferred else TEXT, True)
            rate.setToolTip(f"{stats.rate_hint}\n{detail}")
            metrics.addWidget(rate)
            change = stats.delta_text
            color = RED if stats.delta is not None and stats.delta < 0 else CYAN
            delta = label(change if compact else f"ΔWR {change}", 12, color, True)
            delta.setToolTip(f"ΔWR · {stats.delta_hint}")
            metrics.addWidget(delta)
            if stats.tier:
                (title if compact else metrics).addWidget(badge(tier_text(rec), TIER_COLORS[stats.tier]))
        else:
            metrics.addWidget(label(NO_SAMPLE, 12, MUTED))
        body.addLayout(metrics)
        if compact:
            metrics.addLayout(augment_comment(c, rec, compact=True), 1)
        else:
            metrics.addStretch()
            body.addLayout(augment_comment(c, rec))
        if self._wide:
            actions = QHBoxLayout()
            body.addLayout(actions)
        else:
            actions = title
        tag = augment_badge(rec)
        tag.setToolTip(detail)
        actions.addWidget(cute_icon_label(action_icon(rec)))
        actions.addWidget(tag)
        if self._wide:
            actions.addStretch()
        confirm = button(confirm_text(rec), "primary" if preferred else "")
        confirm.setStyleSheet("padding:1px 6px; font-size:12px;")
        confirm.setToolTip(f"记下「{name}」，这就更新本局出装~")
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
