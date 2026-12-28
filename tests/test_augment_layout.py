"""离屏 Qt 实测卡片、浮窗及切页后的控件内容区，含长卡名与联动装。"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtWidgets import (
    QAbstractScrollArea, QApplication, QCheckBox, QComboBox, QLabel, QLineEdit, QPushButton,
    QStyle, QStyleOptionButton, QStyleOptionComboBox, QStyleOptionFrame, QWidget,
)

from hextech_aram.models import HeroAugmentStat
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.theme import apply_theme


def _text_area(widget):
    # 按当前主题扣除按钮内边距、下拉箭头、复选框等，不能拿整块按钮宽度算文字。
    if isinstance(widget, QComboBox):
        option = QStyleOptionComboBox()
        widget.initStyleOption(option)
        return widget.currentText(), widget.style().subControlRect(
            QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, widget)
    if isinstance(widget, QLineEdit):
        option = QStyleOptionFrame()
        element = QStyle.SE_LineEditContents
    else:
        option = QStyleOptionButton()
        element = QStyle.SE_CheckBoxContents if isinstance(widget, QCheckBox) else QStyle.SE_PushButtonContents
    widget.initStyleOption(option)
    text = widget.text() or (widget.placeholderText() if isinstance(widget, QLineEdit) else "")
    return text, widget.style().subElementRect(element, option, widget)


def _check_controls(surface):
    occupied = {}
    for item in surface.findChildren(QWidget):
        if not item.isVisible() or item.window() is not surface:
            continue
        if isinstance(item, QAbstractScrollArea):
            assert item.horizontalScrollBar().maximum() == 0, item
        if isinstance(item, QLabel):
            text, rect = item.text(), item.contentsRect()
        elif isinstance(item, (QPushButton, QCheckBox, QComboBox, QLineEdit)):
            text, rect = _text_area(item)
        else:
            continue
        if not text:
            continue
        assert item.parentWidget().rect().contains(item.geometry()), text
        if isinstance(item, QLabel) and item.wordWrap():
            assert item.heightForWidth(item.width()) <= item.height(), text
        else:
            metrics = item.fontMetrics()
            lines = text.split("\n")
            assert all(metrics.horizontalAdvance(line) <= rect.width() for line in lines), text
            assert metrics.height() + (len(lines) - 1) * metrics.lineSpacing() <= rect.height(), text
        siblings = occupied.setdefault(item.parentWidget(), [])
        for other, other_text in siblings:
            assert not item.geometry().intersects(other), (text, other_text)
        siblings.append((item.geometry(), text))


@pytest.mark.parametrize("width,height", [(384, 630), (760, 630), (356, 540)])
def test_companion_and_overlay_text_bounds(width, height, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    c = AppController(offline=True, settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db",
                      icon_dir=tmp_path / "icons", seed=123)
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    w = MainWindow(c, register_hotkeys=False)

    def check():
        # 浮窗用零延时定时器合并刷新，刷新后 Qt 还要重新计算换行及滚动范围。
        for _ in range(4):
            app.processEvents()
        assert w.centralWidget().size() == QSize(width, height)
        assert w.overlay.isVisible() and w.overlay.width() == 304
        for surface in (w, w.overlay):
            _check_controls(surface)
        if c.recommendations:
            picker = w.match_view.picker_view
            assert len(picker.confirm_buttons) == len(w.overlay.confirm_buttons) == 3
            assert all(b.isVisible() for b in (*picker.confirm_buttons, *w.overlay.confirm_buttons))
            scroll = w.match_view.currentWidget()
            if height == 630 and not picker.quick.isVisible():
                assert scroll.verticalScrollBar().maximum() == 0
                pos = picker.mapTo(scroll.viewport(), QPoint())
                assert scroll.viewport().rect().contains(QRect(pos, picker.size()))

    try:
        w.show()
        w.overlay.show()
        w.resize(QSize(width, height).grownBy(w.contentsMargins()))
        check()
        c.set_demo(True)
        check()
        c.demo_draw()
        check()
        # 最长分段名、追胡模式及可换行的重试提示同时出现在迷你浮窗中。
        c.set_band("high")
        w.strategy_button.click()
        c.ocr_finished.emit([])
        check()
        assert w.overlay.ocr_feedback.isVisible()
        # 已选联动卡会在出装面板多占一行，仍须给下轮三张卡和全弱提示留够高度。
        c.set_candidates((3081,))
        c.confirm_pick(3081)
        # 三张长卡名同时联动九字装备，先覆盖两位数涨幅、低样本和无样本，再覆盖全弱横幅。
        ids = (1402, 2018, 3078)
        hero = c.hero_id
        stats = c.repo.bundle.bands[c.repo.band].hero_augments
        original = stats[hero]
        item = max(c.repo.get_augment_items(901, 3081), key=lambda ref: len(ref.name))
        for aid in ids:
            monkeypatch.setitem(c.repo.bundle.hero_augment_items, (hero, aid),
                                [replace(item, hero_id=hero, augment_id=aid)])
        for counts in (((700, 550), (49, 49)), ((700, 150), (700, 180), (700, 200))):
            rows = [HeroAugmentStat(g, wins, wins / g, g < 50, hero, aid) for aid, (g, wins) in zip(ids, counts)]
            monkeypatch.setitem(stats, hero, rows)
            c.set_candidates(ids)
            check()
        # 局内返回三选一时，敌方威胁、十人战况入口和联动出装也要一屏显示。
        monkeypatch.setitem(stats, hero, original)
        c.demo_live()
        c.demo_draw()
        check()
        assert c.phase == "Augment" and w.match_view.picker_view.draw_panel.isVisible()
        monkeypatch.setitem(stats, hero, rows)
        c.set_candidates(ids)
        check()
        assert w.match_view.live_view.team_button.isVisible() and w.match_view.live_view.threat.isVisible()
        assert w.match_view.picker_view.reroll_hint.isVisible()
        w.match_view.live_view.quick_button.click()
        check()
        w.match_view.live_view.quick_button.click()
        c.confirm_pick(ids[0])
        check()
        assert w.message.isVisible() and w.message.text() == w.message.toolTip()
        c.demo_live()
        check()
        c.demo_end()
        check()
        for index in (1, 2):
            w.navigate(index)
            check()
    finally:
        w.quit_application()
        app.processEvents()
