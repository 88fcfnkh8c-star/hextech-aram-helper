"""三张卡位保持屏幕顺序，推荐卡片按平滑胜率排列。"""

from PySide6.QtCore import QPointF, QSignalBlocker, QStringListModel, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
    QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ...models import AugmentRecommendation
from ...ocr.augment_matcher import normalize_text
from ..theme import (
    AMBER, BORDER, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, RED, TEXT, TIER_COLORS,
    IconLabel, badge, button, card, clear_layout, display_hero, label,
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
    stripe.setFixedHeight(4)
    stripe.setStyleSheet(
        f"border: none; border-radius: 2px; background: qlineargradient(x1:0,y1:0,x2:1,y2:0,{stops});"
    )
    return stripe


class _WinRateBar(QProgressBar):
    """各卡共用 0～100% 刻度，细线标出当前英雄的基准胜率。"""

    def __init__(self, rec):
        super().__init__()
        self.setTextVisible(False)
        self.setRange(0, 10000)
        self.setValue(round(rec.smoothed_win_rate * 10000) if rec.games else 0)
        self.setFixedHeight(5)
        self.baseline = rec.smoothed_win_rate - rec.delta_win_rate if rec.games else None
        color = GOLD if rec.is_best else CYAN if rec.delta_win_rate >= 0 else RED
        self.setStyleSheet(
            f"QProgressBar {{border: none; background: {BORDER}; border-radius: 2px;}}"
            f"QProgressBar::chunk {{background: {color}; border-radius: 2px;}}"
        )
        if rec.games:
            self.setToolTip(f"平滑胜率 {rec.smoothed_win_rate:.2%}，白线为英雄基准胜率 {self.baseline:.2%}")

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.baseline is not None:
            painter = QPainter(self)
            painter.setPen(QPen(QColor(TEXT), 2))
            x = self.baseline * (self.width() - 1)
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            painter.end()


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
        root.setSpacing(8)

        heading = QHBoxLayout()
        heading.addWidget(label("海克斯三选一", 19, TEXT, True))
        heading.addStretch()
        self.ocr_button = button("", "accent")
        self.ocr_button.clicked.connect(lambda: controller.request_ocr())
        image = button("导入图片")
        image.clicked.connect(self._open_image)
        calibrate = button("校准识别区域")
        calibrate.clicked.connect(lambda: controller.calibrate_requested.emit())
        for widget in (self.ocr_button, image, calibrate):
            heading.addWidget(widget)
        self.image_button = image
        root.addLayout(heading)

        controls = QHBoxLayout()
        controls.addWidget(label("当前英雄", 13, MUTED))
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
        controls.addStretch(1)
        self.rarity_combo = QComboBox()
        self.rarity_combo.addItem("全部稀有度", None)
        for key in ("prismatic", "gold", "silver"):
            self.rarity_combo.addItem(RARITY_NAMES[key], key)
        self.draw_button = button("随机抽取", "primary")
        self.draw_button.clicked.connect(lambda: controller.demo_draw(self.rarity_combo.currentData()))
        controls.addWidget(self.rarity_combo)
        controls.addWidget(self.draw_button)
        root.addLayout(controls)

        fields = QHBoxLayout()
        fields.setSpacing(8)
        self.inputs = [_AugmentInput(controller, slot) for slot in range(1, 4)]
        for field in self.inputs:
            fields.addWidget(field, 1)
            field.textChanged.connect(self._manual)
        root.addLayout(fields)
        self.cards = QHBoxLayout()
        self.cards.setSpacing(8)
        self.confirm_buttons: list[QPushButton] = []
        root.addLayout(self.cards, 4)

        selection = card()
        picked = QHBoxLayout(selection)
        picked.setContentsMargins(10, 6, 10, 6)
        self.picked_title = label("", 13, GOLD, True)
        picked.addWidget(self.picked_title)
        self.picked_layout = QGridLayout()
        picked.addLayout(self.picked_layout, 1)
        self.clear_button = button("清空")
        self.clear_button.clicked.connect(lambda: controller.clear_picks())
        picked.addWidget(self.clear_button)
        root.addWidget(selection)
        root.addStretch(1)

        controller.mode_changed.connect(self._show_draw)
        controller.ocr_busy_changed.connect(self._show_ocr)
        controller.settings_changed.connect(self._show_ocr)
        controller.band_changed.connect(self._load_heroes)
        controller.data_changed.connect(self._load_heroes)
        controller.data_changed.connect(self._show_picks)
        controller.hero_changed.connect(self._restore_hero)
        controller.recommendations_changed.connect(self._show_cards)
        controller.picks_changed.connect(self._show_picks)
        self._load_heroes()
        self._show_draw()
        self._show_ocr()
        self._show_picks()
        self._show_cards()

    def _show_draw(self):
        self.rarity_combo.setVisible(self.controller.demo)
        self.draw_button.setVisible(self.controller.demo)

    def _show_ocr(self):
        c = self.controller
        self.ocr_button.setText("正在识别…" if c.ocr_busy else f"截屏识别   {c.settings.ocr_hotkey}")
        self.ocr_button.setEnabled(not c.ocr_busy)
        self.image_button.setEnabled(not c.ocr_busy)

    def _open_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择三卡截图", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.controller.request_ocr(path)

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
        for i in range(3):
            if i < len(c.recommendations):
                panel = self._choice(i, c.recommendations[i])
            else:
                panel = self._empty_choice(i)
            self.cards.addWidget(panel, 1)

    def _empty_choice(self, index):
        panel = card()
        panel.setMinimumHeight(280)
        box = QVBoxLayout(panel)
        box.addStretch()
        title, hint = (
            ("截屏识别", "三张卡片出现后，按识别快捷键"),
            ("手动搜索", "也可在上方填写一至三个海克斯名称"),
            ("确认选择", "核对卡片位置，选择后自动更新出装"),
        )[index]
        for text, size, color in (
            (f"◇  0{index + 1}  ◇", 20, GOLD),
            (title, 16, TEXT),
            (hint, 12, MUTED),
        ):
            line = label(text, size, color, wrap=True)
            line.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(line)
        box.addStretch()
        return panel

    def _choice(self, index: int, rec: AugmentRecommendation):
        c = self.controller
        meta = c.repo.get_augment(rec.augment_id)
        panel = card(rec.is_best)
        panel.setMinimumHeight(280)
        if rec.is_best:
            panel.setStyleSheet(
                "QFrame#highlight {border: 1px solid #E9BD70; border-top-color: #FFDF96;"
                "background: qlineargradient(x1:0,y1:0,x2:0.45,y2:1,"
                "stop:0 #473B2F,stop:0.32 #292C3A,stop:0.72 #15243B,stop:1 #19283C);}"
            )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 7, 10, 10)
        layout.setSpacing(6)
        layout.addWidget(_ribbon(meta.rarity if meta else None))
        rank = QHBoxLayout()
        rank.setSpacing(4)
        position = f"第 {index + 1} 名" if rec.games else "未评级"
        if rec.is_best:
            best = badge("★ TOP PICK")
            best.setStyleSheet(
                "color: #39200B; border: 1px solid #FFE6AD; border-radius: 5px; padding: 1px 5px;"
                "font-weight: 700; font-size: 12px;"
                "background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #EFB35D,stop:1 #FFECB0);"
            )
            rank.addWidget(best)
        else:
            rank.addWidget(badge(position, MUTED))
        rank.addStretch()
        if meta:
            rank.addWidget(badge(RARITY_NAMES[meta.rarity], RARITY_COLORS[meta.rarity]))
        if rec.tier:
            rank.addWidget(badge(rec.tier, TIER_COLORS[rec.tier]))
        layout.addLayout(rank)
        title = QHBoxLayout()
        color = RARITY_COLORS[meta.rarity] if meta else BORDER
        title.addWidget(IconLabel(c, "augment", rec.augment_id, 40, border_color=color))
        name = meta.name if meta else f"海克斯 {rec.augment_id}"
        identity = QVBoxLayout()
        identity.setSpacing(0)
        identity.addWidget(label(name, 16, TEXT, True, True))
        slot = c.card_slots.index(rec.augment_id) + 1
        identity.addWidget(label(f"卡片 {slot}  ·  {('左侧', '中间', '右侧')[slot - 1]}", 12, MUTED))
        title.addLayout(identity, 1)
        layout.addLayout(title)

        captions = QHBoxLayout()
        captions.addWidget(label("平滑胜率", 12, MUTED))
        captions.addStretch()
        captions.addWidget(label("相对基准", 12, MUTED))
        stats = QVBoxLayout()
        stats.setSpacing(0)
        stats.addLayout(captions)
        score = QHBoxLayout()
        score.setSpacing(2)
        value = f"{rec.smoothed_win_rate:.2%}" if rec.games else "—"
        win_rate = label(value, 24, GOLD if rec.is_best else TEXT, True)
        win_rate.setToolTip("贝叶斯平滑胜率，使用相当于 300 场的英雄平均胜率作为先验")
        score.addWidget(win_rate)
        score.addStretch()
        if rec.games:
            color = CYAN if rec.delta_win_rate >= 0 else RED
            delta = badge(f"ΔWR {rec.delta_win_rate * 100:+.2f}", color)
            delta.setToolTip(rec.reasons[1])
            score.addWidget(delta)
        else:
            score.addWidget(label("—", 13, MUTED))
        stats.addLayout(score)
        layout.addLayout(stats)
        layout.addWidget(_WinRateBar(rec))
        raw = f"{rec.raw_win_rate:.2%}" if rec.raw_win_rate is not None else "—"
        sample = f"原始 {raw}  ·  {rec.games:,} 场"
        if rec.low_sample:
            sample += "  ·  低样本" if rec.games else "  ·  无样本"
        layout.addWidget(label(sample, 12, AMBER if rec.low_sample else MUTED, wrap=True))
        effect = (meta.description or meta.tooltip or meta.summary) if meta else ""
        description = label(effect or "效果以游戏内说明为准。", 13, TEXT, wrap=True)
        if meta and meta.tooltip:
            description.setToolTip(meta.tooltip)
        layout.addWidget(description)
        layout.addStretch()
        if not rec.games:
            layout.addWidget(label("当前英雄暂无样本，无法评级。", 12, MUTED, wrap=True))
        if rec.linked_items:
            linked = QHBoxLayout()
            linked.addWidget(IconLabel(c, "item", rec.linked_items[0].item_id, 22, border_color=GOLD))
            items = "、".join(i.name for i in rec.linked_items)
            linked.addWidget(label(f"联动  {items}", 12, GOLD, wrap=True), 1)
            layout.addLayout(linked)
        confirm = button("确认已选", "primary" if rec.is_best else "")
        confirm.clicked.connect(lambda: c.confirm_pick(rec.augment_id))
        self.confirm_buttons.append(confirm)
        layout.addWidget(confirm)
        return panel

    def _show_picks(self):
        c = self.controller
        clear_layout(self.picked_layout)
        self.picked_title.setText(f"本局已选  {len(c.picked_ids)}")
        self.clear_button.setEnabled(bool(c.picked_ids))
        if not c.picked_ids:
            self.picked_layout.addWidget(label("确认选择后，局内出装建议会同步更新", 13, MUTED))
        for i, aid in enumerate(c.picked_ids):
            meta = c.repo.get_augment(aid)
            name = meta.name if meta else f"海克斯 {aid}"
            chip = button(f"{name}  ×")
            chip.setStyleSheet("padding: 2px 6px; font-size: 12px;")
            chip.setToolTip(f"移除「{name}」")
            chip.clicked.connect(lambda checked=False, ident=aid: c.remove_pick(ident))
            self.picked_layout.addWidget(chip, i // 3, i % 3, Qt.AlignmentFlag.AlignLeft)
