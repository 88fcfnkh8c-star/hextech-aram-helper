"""伴侣窗与只读 HUD 的跨组件验收。使用真实 Qt 绘制，不访问玩家设置和设备。"""

import os
import sys
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

from hextech_aram.config import (
    APP_VERSION, DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS, DEFAULT_UPDATE_SOURCE,
    HUD_CHOICES, HUD_SWITCHES, VISIBILITY_SETTINGS, AppSettings,
)
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ui import hud_monitor
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.theme import IconLabel, apply_theme, brand_icon
from hextech_aram.ui.views.settings_view import SettingsDialog


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    apply_theme(application)
    return application


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _, exc, tb: errors.append(exc))
    c = AppController(offline=True, settings_path=tmp_path / "settings.json", db_path=tmp_path / "history.db",
                      icon_dir=tmp_path / "icons", seed=123)
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        app.processEvents()
        yield w
    finally:
        w.quit_application()
        app.processEvents()
        assert not errors
        assert not w.hud_monitor.hud.isVisible() and not w.settings_dialog.isVisible()


def _drag(widget, delta):
    origin = widget.rect().center()
    QTest.mousePress(widget, Qt.LeftButton, pos=origin)
    QTest.mouseMove(widget, origin + delta)
    QTest.mouseRelease(widget, Qt.LeftButton, pos=origin + delta)


def _click_row(table, row):
    item = table.item(row, 1)
    table.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(item).center())
    QApplication.processEvents()


def test_visible_icon_retries_after_sync_and_renders_cached_pixmap(app, tmp_path, monkeypatch):
    c = AppController(offline=True, settings_path=tmp_path / "settings.json", db_path=tmp_path / "history.db",
                      icon_dir=tmp_path / "icons")
    # 只开放请求排队，手动控制两代下载的完成顺序，不访问网络。
    callbacks = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: callbacks.append(done))
    c.offline = False
    hero = c.repo.get_hero(c.hero_id)
    icon = IconLabel(c, "hero", hero.hero_id)
    try:
        icon.show()
        assert len(callbacks) == 1 and icon.text() == hero.name[:1]
        c._publish_snapshot(c.repo.snapshot)
        assert len(callbacks) == 2 and icon.isVisible()

        path = c.icons._target("heroes", hero.hero_id, hero.icon_url)
        path.parent.mkdir(parents=True)
        source = QPixmap(32, 32)
        source.fill(Qt.cyan)
        assert source.save(str(path))
        callbacks[0](path, None)
        assert icon.text() == hero.name[:1] and ("hero", hero.hero_id) in c._icon_pending
        assert c.request_icon("hero", hero.hero_id) == str(path)
        callbacks[1](path, None)
        pixmap = icon.pixmap()
        assert not pixmap.isNull() and not icon.text()
        image = pixmap.toImage()
        assert image.pixelColor(0, 0).alpha() == 0
        assert image.pixelColor(image.rect().center()).alpha() == 255

        icon.hide()
        c._publish_snapshot(c.repo.snapshot)
        assert not c._icon_paths
        icon.set_icon(None)
        icon.set_icon(hero.hero_id)
        assert not icon.pixmap().isNull()
        c._publish_snapshot(c.repo.snapshot)
        icon.show()
        assert not icon.pixmap().isNull() and ("hero", hero.hero_id) in c._icon_paths
        icon.set_icon(None)
        assert icon.text() == "◇"
        icon.set_icon(hero.hero_id)
        assert not icon.pixmap().isNull() and len(callbacks) == 2
    finally:
        icon.close()
        c.shutdown()


def test_frameless_companion_navigation_and_resize(window, app):
    w = window
    assert w.size() == QSize(384, 630) and w.minimumSize() == QSize(356, 540)
    assert w.windowFlags() & Qt.FramelessWindowHint and w.testAttribute(Qt.WA_TranslucentBackground)
    assert w.grab().toImage().pixelColor(0, 0).alpha() == 0
    assert [b.text() for b in w.nav_buttons] == ["对局", "榜单", "战绩"]
    assert w.stack.count() == 3 and not w.settings_dialog.isVisible()
    assert APP_VERSION in w.connection.toolTip()
    assert all(k in w.keys.text() for k in ("F1", "F8", "F10"))
    assert w.match_view.idle.isVisible()
    assert len([i for i in w.match_view.idle.findChildren(IconLabel) if i.isVisible()]) == 10
    for control in w.nav_buttons:
        QTest.mouseClick(control, Qt.LeftButton)
        app.processEvents()
        assert control.isChecked() and w.stack.currentWidget() is w.pages[w.nav_buttons.index(control)]
    w.expand_button.click()
    assert w.wide and w.size() == QSize(760, 630)
    w.expand_button.click()
    assert not w.wide and w.size() == QSize(384, 630)
    origin = w.pos()
    _drag(w.bar, QPoint(4, 7))
    assert w.pos() == origin + QPoint(4, 7)
    _drag(w.bottom_grip, QPoint(0, 28))
    _drag(w.right_grip, QPoint(12, 0))
    assert w.size() == QSize(396, 658)
    w.band_actions["high"].trigger()
    w.strategy_button.click()
    assert "前 5%" in w.band_button.text() and w.strategy_button.text() == "追胡"
    assert w.controller.repo.band == "high" and w.settings_view.strategy.currentData() == "highroll"


def test_search_rankings_filters_and_top_ten(window, app):
    w, ranks = window, window.tier_view
    query = w.match_view.search
    query.setText("Yasuo")
    QTest.keyClick(query, Qt.Key_Return)
    assert w.stack.currentIndex() == 1 and ranks.selected_id == 157
    assert ranks.detail_panel.isVisible() and not ranks.list_panel.isVisible()
    assert "返回英雄榜" in ranks.back_button.text()
    ranks.back_button.click()
    assert ranks.table.rowCount() == 173
    _click_row(ranks.table, 0)
    assert ranks.detail_panel.isVisible() and ranks.simulate_button.isEnabled()
    ranks.back_button.click()
    ranks.augment_button.click()
    assert ranks.table.rowCount() == 238
    stats = w.controller.recommender.list_global_augments()
    chosen = next(s for s in stats if len(s.top_heroes) == 10)
    ranks.rarity_combo.setCurrentIndex(ranks.rarity_combo.findData(chosen.rarity))
    assert ranks.table.rowCount() == sum(s.rarity == chosen.rarity for s in stats)
    ranks.search.setText(chosen.name)
    index = next(i for i in range(ranks.table.rowCount())
                 if ranks.table.item(i, 0).data(Qt.UserRole) == chosen.augment_id)
    _click_row(ranks.table, index)
    assert "返回海克斯榜" in ranks.back_button.text() and ranks.top_heroes == chosen.top_heroes
    avatars = [i.ident for i in ranks.detail_panel.findChildren(IconLabel) if i.isVisible() and i.kind == "hero"]
    assert avatars == [row[0] for row in chosen.top_heroes]
    labels = {l.text() for l in ranks.detail_panel.findChildren(QLabel) if l.isVisible()}
    for _, rate, delta, games in chosen.top_heroes:
        assert {f"{rate:.1%}", f"{delta:+.1%}", f"{games:,}"} <= labels
    w.expand_button.click()
    app.processEvents()
    assert ranks.list_panel.isVisible() and ranks.detail_panel.isVisible() and not ranks.back_button.isVisible()
    assert all(area.horizontalScrollBar().maximum() == 0 for area in w.findChildren(QScrollArea) if area.isVisible())
    w.expand_button.click()
    ranks.back_button.click()
    w.navigate(0)
    query.setText(chosen.name)
    QTest.keyClick(query, Qt.Key_Return)
    assert ranks.selected_id == chosen.augment_id and ranks.detail_panel.isVisible()


def test_settings_dialog_persists_hud_visibility_shortcuts_and_sources(window, app, monkeypatch):
    w, c = window, window.controller
    w.settings_button.click()
    app.processEvents()
    dialog = w.settings_dialog
    assert isinstance(dialog, SettingsDialog) and dialog.isVisible() and dialog.size() == QSize(520, 600)
    assert dialog.windowFlags() & Qt.FramelessWindowHint
    assert dialog.testAttribute(Qt.WA_TranslucentBackground)
    origin = dialog.pos()
    _drag(dialog.bar, QPoint(8, 6))
    assert dialog.pos() == origin + QPoint(8, 6)
    view = dialog.view
    assert view.tabs.count() == 4
    for key, options in HUD_CHOICES.items():
        combo = getattr(view, key)
        for value in options:
            combo.setCurrentIndex(combo.findData(value))
            assert getattr(AppSettings.load(c.settings_path), key) == value
    for name in (*HUD_SWITCHES, *VISIBILITY_SETTINGS):
        old = getattr(c.settings, name)
        getattr(view, name).click()
        assert getattr(AppSettings.load(c.settings_path), name) is not old
    view.tab_group.button(1).click()
    view.peek_hotkey.setCurrentIndex(view.peek_hotkey.findData("F2"))
    for field, key in ((view.ocr_hotkey, "F5"), (view.overlay_hotkey, "F6"), (view.hide_hotkey, "F7")):
        field.setText(key)
        QTest.keyClick(field, Qt.Key_Return)
    saved = AppSettings.load(c.settings_path)
    assert (saved.peek_hotkey, saved.ocr_hotkey, saved.overlay_hotkey, saved.hide_hotkey) == ("F2", "F5", "F6", "F7")
    monkeypatch.setattr("hextech_aram.ui.main_window.find_lol_game_window", lambda: None)
    view.calibrate_titles_button.click()
    assert w.calibrator.titles and not dialog.isVisible()
    w.calibrator.regions[0] = (.1, .45, .2, .09)
    w.calibrator.accept()
    assert dialog.isVisible() and AppSettings.load(c.settings_path).card_title_regions[0] == (.1, .45, .2, .09)
    assert c.settings.ocr_regions == list(DEFAULT_OCR_REGIONS)
    view.reset_button.click()
    assert AppSettings.load(c.settings_path).card_title_regions == list(DEFAULT_CARD_TITLE_REGIONS)
    view.tab_group.button(2).click()
    view.sync_interval.setValue(24)
    view.data_mirror.setCurrentIndex(view.data_mirror.findData("fastly"))
    view.update_source.clear()
    view.update_source.editingFinished.emit()
    view.reset_update_source.click()
    assert c.settings.update_source == DEFAULT_UPDATE_SOURCE
    assert c.settings.data_mirror == "fastly" and c.settings.auto_sync_interval_hours == 24
    view.tab_group.button(3).click()
    view.demo_button.click()
    assert AppSettings.load(c.settings_path) == c.settings and c.demo
    view.scene_buttons[1].click()
    assert not dialog.isVisible() and c.phase == "Augment" and len(c.recommendations) == 3


def test_hud_preview_action_badges_backgrounds_and_passthrough(window, app):
    w, monitor = window, window.hud_monitor
    w.match_view.preview_button.click()
    assert monitor.preview_timer.isActive() and monitor.preview_timer.interval() == 5000
    w.tray_preview.trigger()
    assert not monitor.hud.isVisible()
    w.settings_button.click()
    w.settings_view.preview_button.click()
    labels = monitor.hud.labels
    assert [panel.action for panel in labels] == ["★ 首选", "可选", "↻ 重随"]
    assert len({panel.accent for panel in labels}) == 3
    assert all(panel.rate.endswith("%") and panel.tier for panel in labels)
    assert labels[0].delta.startswith("+") and labels[2].delta.startswith("-")
    for mode, alpha in (("transparent", 0), ("translucent", 219), ("solid", 250)):
        combo = w.settings_view.hud_background_mode
        combo.setCurrentIndex(combo.findData(mode))
        app.processEvents()
        for panel in (*labels, monitor.hud.drawer):
            assert panel.isVisible() and panel.mode == mode
            assert panel.windowFlags() & Qt.WindowTransparentForInput
            assert panel.windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert panel.testAttribute(Qt.WA_TransparentForMouseEvents) and panel.testAttribute(Qt.WA_ShowWithoutActivating)
            image = panel.grab().toImage()
            assert image.pixelColor(12, 4).alpha() == alpha
            assert image.pixelColor(20, 1) != image.pixelColor(70, 1)
    monitor.preview_timer.timeout.emit()
    assert not monitor.hud.isVisible() and not w.controller.candidate_ids


def test_icon_drawer_hold_and_corner_grace_period(window, app, monkeypatch, tmp_path):
    w, c = window, window.controller
    monitor, game = w.hud_monitor, WindowRect(0, 0, 1280, 720)
    c.set_hud_preference("hud_auto_scan", False)
    match = c.simulator.live_match(c.hero_id)
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=match))
    path = tmp_path / "cached.png"
    assert brand_icon("hextech_emblem.png").pixmap(48, 48).save(str(path))
    monkeypatch.setattr(c, "request_icon", lambda kind, ident: path)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (11, game, True))
    held, cursor = Mock(return_value=True), Mock(return_value=None)
    timer = Mock(return_value=100.)
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", held)
    monkeypatch.setattr(window_tracker, "get_cursor_pos", cursor)
    monkeypatch.setattr(hud_monitor, "monotonic", timer)
    monitor.tick()
    held.assert_called_once_with(0x70)
    panel = monitor.hud.drawer
    assert panel.isVisible() and panel.width() == 308 and not panel.grab().isNull()
    assert ("hero", c.hero_id) in panel.pixmaps and len(panel.core) == 3
    assert all(("item", iid) in panel.pixmaps for iid in panel.core)
    held.return_value = False
    monitor._peek_tick()
    assert not panel.isVisible()
    cursor.return_value = (1280 - 48, 47)
    monitor._peek_tick()
    assert panel.isVisible()
    cursor.return_value = (1280 - 49, 47)
    timer.return_value = 101.79
    monitor._peek_tick()
    assert panel.isVisible()
    timer.return_value = 101.81
    monitor._peek_tick()
    assert not panel.isVisible()
    c.set_hud_preference("corner_position", "top_left")
    cursor.return_value = (47, 47)
    monitor.tick()
    assert panel.isVisible() and panel.x() == 12


def test_game_auto_hide_f10_f8_and_real_settlement(window, monkeypatch):
    w, c = window, window.controller
    w.settings_button.click()
    c._apply_snapshot(MatchSnapshot("GameStart"))
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=c.simulator.live_match(c.hero_id)))
    assert not w.isVisible() and not w.settings_dialog.isVisible() and c.main_window_hidden
    ocr, _, hide = c.hotkeys.actions
    hide()
    assert w.overlay.isVisible() and not w.isVisible()
    hide()
    assert not w.overlay.isVisible() and w.hud_monitor.paused
    matches = c.matcher.match_card_texts(["尖端发明家", "泰坦的坚决", "珠光护手"])
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: done(matches, None))
    ocr()
    QTest.qWait(180)
    assert w.overlay.isVisible() and not w.isVisible()
    assert c.card_slots == tuple(m.augment_id for m in matches)
    c._apply_snapshot(MatchSnapshot("EndOfGame"))
    assert w.isVisible() and not c.main_window_hidden and not w.hud_monitor.paused
