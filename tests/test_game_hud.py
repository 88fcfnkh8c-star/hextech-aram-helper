"""离屏验证局内贴片、出装预览和客户端吸附，避免访问真实桌面。"""

import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMargins, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from hextech_aram.config import AppSettings
from hextech_aram.data.repository import DataRepository
from hextech_aram.models import AugmentRecommendation, BuildAdvice, DetectedHudCard
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import HudScanResult
from hextech_aram.ui import game_hud
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.hud_monitor import HudMonitor, _in_corner
from hextech_aram.ui.theme import apply_theme

GAME = WindowRect(0, 0, 800, 600)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    apply_theme(instance)
    return instance


@pytest.fixture
def hud(app):
    window = QWidget()
    repo = Mock()
    repo.get_hero.return_value = SimpleNamespace(name="英雄")
    repo.get_augment.return_value = SimpleNamespace(name="测试海克斯")
    controller = SimpleNamespace(settings=AppSettings(), repo=repo, build_advice=None, picked_ids=(),
                                 icon_ready=Mock(), data_changed=Mock(), request_icon=lambda *_: None)
    result = game_hud.GameHud(controller, window)
    try:
        yield result
    finally:
        result.close()
        window.close()


def test_hud_passthrough_slot_order_and_label_settings(hud, app):
    settings = hud.controller.settings
    cards = tuple(DetectedHudCard(i, ident, "", 1, region)
                  for i, (ident, region) in enumerate(zip((2, None, 1), settings.card_title_regions)))
    recs = [AugmentRecommendation(1, .54, smoothed_win_rate=.54, games=700, action_label="首选",
                                  tier="S", tier_cn="强"),
            AugmentRecommendation(2, .45, smoothed_win_rate=.45, games=2300, action_label="建议重随",
                                  tier="D", tier_cn="避")]
    tops = []
    for position, mode in zip(("above", "inside_top", "below"), ("transparent", "translucent", "solid")):
        settings.hud_label_position, settings.hud_background_mode = position, mode
        hud.update_cards(GAME, cards, recs)
        app.processEvents()
        assert hud.isVisible()
        for i, panel in enumerate(hud.labels):
            assert panel.isVisible() and panel.mode == mode
            alpha = panel.grab().toImage().pixelColor(12, 4).alpha()
            assert alpha == {"transparent": 112, "translucent": 219, "solid": 250}[mode]
            assert panel.windowFlags() & Qt.WindowTransparentForInput
            assert panel.windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert panel.testAttribute(Qt.WA_ShowWithoutActivating)
            assert panel.testAttribute(Qt.WA_TransparentForMouseEvents)
            title = game_hud._title_rect(QRect(0, 0, 800, 600), cards[i].rect_ratio)
            assert panel.geometry().center().x() == title.center().x()
            assert not panel.geometry().intersects(title)
        tops.append(hud.labels[0].y())
        assert "建议重随" in hud.labels[0].rows[0][0]
        assert "待识别" in hud.labels[1].rows[0][0]
        assert all(s in hud.labels[2].rows[0][0] for s in ("首选", "强", "54.0%"))
    assert tops[0] < tops[1] < tops[2]
    settings.hud_overlay_enabled = False
    hud.update_cards(GAME, cards, recs)
    assert not hud.isVisible()


def test_card_names_and_badges_fit_at_default_and_reduced_width(hud, monkeypatch):
    names = {1: "战争交响乐", 2: "弹跳蜜蜂", 3: "战争交响乐"}
    hud.controller.repo.get_augment.side_effect = lambda ident: SimpleNamespace(name=names[ident])
    cards = tuple(DetectedHudCard(i, i + 1, "", 1, region)
                  for i, region in enumerate(hud.controller.settings.card_title_regions))
    recs = [AugmentRecommendation(i, .54, smoothed_win_rate=.62, delta_win_rate=.114, games=700,
                                  action_label=action, tier=tier, tier_cn=cn,
                                  linked_items=(Mock(),) if i == 1 else ())
            for i, (action, tier, cn) in enumerate((("首选", "S+", "夯"), ("可选", "A", "强"),
                                                    ("建议重随", "D", "避")), 1)]
    rendered = {}
    draw = game_hud._Panel._text

    def record(panel, painter, rect, text, *args, **kwargs):
        draw(panel, painter, rect, text, *args, **kwargs)
        rendered[text] = painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width())

    monkeypatch.setattr(game_hud._CardTagPanel, "_text", record)
    for width, expected in ((1920, 240), (1080, 208), (800, 166)):
        hud.update_cards(WindowRect(0, 0, width, 600), cards, recs)
        for i, panel in enumerate(hud.labels):
            assert panel.isVisible() and panel.width() == expected and panel.height() == 66
            if i:
                assert panel.x() > hud.labels[i - 1].geometry().right()
            rendered.clear()
            panel.grab()
            for text in (names[i + 1], panel.action, panel.tier, panel.rate, panel.delta):
                assert rendered[text] == text
            if i == 0:
                assert rendered["联动装"] == "联动装"


def test_card_near_client_edge_remains_centered_and_inside_game(hud):
    card = DetectedHudCard(0, None, "", 0, (.01, .40, .14, .08))
    hud.update_cards(GAME, (card,), [])
    panel = hud.labels[0]
    assert panel.isVisible() and panel.geometry().left() >= 0
    assert panel.geometry().center().x() == game_hud._title_rect(QRect(0, 0, 800, 600), card.rect_ratio).center().x()


def test_peek_build_and_clear_independently(hud, app):
    c = hud.controller
    c.build_advice = BuildAdvice(1, (1, 2), optional_items=(3,), next_item=2)
    c.repo.get_item.side_effect = lambda ident: SimpleNamespace(name={1: "鞋子", 2: "无尽", 3: "饮血"}[ident])
    hud.peek(GAME, True)
    app.processEvents()
    assert hud.drawer.isVisible() and hud.drawer.geometry().right() == 787
    assert hud.drawer.windowFlags() & Qt.WindowTransparentForInput
    text = "".join(row[0] for row in hud.drawer.rows)
    assert "下一件  无尽" in text and "鞋子 → 无尽" in text and "备选  饮血" in text
    hud.update_cards(GAME, (), [])
    assert hud.drawer.isVisible()
    c.settings.corner_position = "top_left"
    hud.peek(GAME, True)
    assert hud.drawer.x() == 12
    hud.peek(GAME, False)
    assert not hud.isVisible()
    card = DetectedHudCard(0, 10, "", 1, (.2, 0, .2, .08))
    c.settings.card_title_regions[0] = card.rect_ratio
    hud.update_cards(GAME, (card,), [AugmentRecommendation(10, 0, action_label="暂无样本")])
    hud.peek(GAME, True)
    assert hud.labels[0].y() >= 48 and hud.drawer.y() > 48
    assert hud.labels[0].rows[0][0] == "暂无样本"
    hud.update_cards(GAME, (), [])
    assert not hud.labels[0].isVisible() and hud.drawer.isVisible()
    hud.hide()
    assert not hud.isVisible()


def test_mixed_dpi_dock_only_when_frame_fits(hud, monkeypatch):
    screens = [
        Mock(geometry=lambda: QRect(0, 0, 1920, 1080), devicePixelRatio=lambda: 1,
             availableGeometry=lambda: QRect(0, 0, 1920, 1040)),
        Mock(geometry=lambda: QRect(-3200, 0, 1600, 900), devicePixelRatio=lambda: 2,
             availableGeometry=lambda: QRect(-3200, 0, 1600, 860)),
    ]
    monkeypatch.setattr(game_hud, "QGuiApplication", SimpleNamespace(screens=lambda: screens))
    rect = WindowRect(-3000, 400, 1400, 1200)
    assert game_hud._desktop_area(rect)[0] == QRect(-3100, 200, 700, 600)
    margins = QMargins(16, 16, 16, 16)
    frame = QRect(0, 0, 760, 700).marginsAdded(margins)
    window = hud.main_window = Mock(frameGeometry=lambda: QRect(frame), move=Mock(side_effect=frame.moveTopLeft))
    window.contentsMargins.return_value = margins
    window.isVisible.return_value = True
    window.isMinimized.return_value = window.isMaximized.return_value = window.isFullScreen.return_value = False
    hud.dock(rect)
    hud.dock(rect)
    window.move.assert_called_once_with(QPoint(-2414, 144))
    assert frame.marginsRemoved(margins) == QRect(-2398, 160, 760, 700)
    assert window.setMask.call_args.args[0].boundingRect().left() == margins.left()
    hud.dock(WindowRect(-3000, 400, 2400, 1200))
    window.isVisible.return_value = False
    hud.dock(WindowRect(0, 0, 800, 600))
    assert window.move.call_count == 1


def test_corner_uses_dpi_of_the_trigger_screen(app, monkeypatch):
    screens = [
        Mock(geometry=lambda: QRect(-2560, 0, 1280, 720), devicePixelRatio=lambda: 2),
        Mock(geometry=lambda: QRect(0, 0, 1920, 1080), devicePixelRatio=lambda: 1),
    ]
    monkeypatch.setattr(game_hud, "QGuiApplication", SimpleNamespace(screens=lambda: screens))
    rect = WindowRect(-120, 100, 900, 720)
    assert _in_corner(rect, "top_left", (-25, 195))
    assert not _in_corner(rect, "top_left", (-24, 195))
    assert not _in_corner(rect, "top_left", (-25, 196))
    assert _in_corner(rect, "top_right", (732, 147))
    assert not _in_corner(rect, "top_right", (731, 147))
    assert not _in_corner(rect, "top_right", (780, 100))


def test_labels_and_drawer_use_their_own_monitor_origins_and_dpr(hud, monkeypatch):
    screens = [
        Mock(geometry=lambda: QRect(-2400, 0, 1600, 900), devicePixelRatio=lambda: 1.5),
        Mock(geometry=lambda: QRect(0, 0, 1920, 1080), devicePixelRatio=lambda: 1.),
    ]
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: screens, platformName=lambda: "offscreen"))
    settings = hud.controller.settings
    rect = WindowRect(-760, 60, 1760, 960)
    cards = tuple(DetectedHudCard(i, None, "", 0, region)
                  for i, region in enumerate(settings.card_title_regions))
    settings.hud_label_position = "above"
    hud.update_cards(rect, cards, [])
    for i, label in enumerate(hud.labels):
        anchor = game_hud._title_rect(QRect(-760, 60, 1760, 960), cards[i].rect_ratio).center().x()
        expected = -2400 + (anchor + 2400) / 1.5 if i == 0 else anchor
        assert label.isVisible() and abs(label.geometry().center().x() - expected) <= 1
        assert label.y() == (128 if i == 0 else 228)
    settings.corner_position = "top_left"
    hud.peek(rect, True)
    assert hud.drawer.geometry() == QRect(-1295, 52, 308, 58)
    settings.corner_position = "top_right"
    hud.peek(rect, True)
    assert hud.drawer.geometry() == QRect(680, 72, 308, 58)


def test_vertical_monitor_split_uses_the_chosen_label_edge(hud, monkeypatch):
    screens = [
        Mock(geometry=lambda: QRect(0, -1620, 1280, 1080), devicePixelRatio=lambda: 1.5),
        Mock(geometry=lambda: QRect(0, 0, 1920, 1080), devicePixelRatio=lambda: 1.),
    ]
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: screens, platformName=lambda: "offscreen"))
    settings = hud.controller.settings
    rect = WindowRect(0, -500, 1920, 1400)
    card = DetectedHudCard(1, None, "", 0, settings.card_title_regions[1])
    settings.hud_label_position = "above"
    hud.update_cards(rect, (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == -712
    settings.hud_label_position = "below"
    hud.update_cards(rect, (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == 556
    # 卡片上边缘在下屏 y=10，而贴片本身在上屏，应采用上屏缩放。
    settings.hud_label_position = "above"
    hud.update_cards(WindowRect(0, -340, 1920, 1400), (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == -605
    # 左上角在上屏，但抽屉中心仍在下屏。
    settings.corner_position = "top_left"
    hud.peek(WindowRect(0, -10, 1920, 1080), True)
    assert hud.drawer.geometry() == QRect(12, 2, 308, 58)


def test_native_passthrough_preserves_qt_flags(monkeypatch):
    api = Mock()
    monkeypatch.setattr(game_hud.ctypes, "WinDLL", lambda name: api, raising=False)
    hwnd = 0x100000123
    initial = 0x00000088
    expected = initial | 0x08080020
    api.GetWindowLongW.side_effect = [initial, expected, initial, initial]
    assert game_hud._native_passthrough(hwnd)
    api.SetWindowLongW.assert_called_once_with(hwnd, -20, expected)
    assert not game_hud._native_passthrough(hwnd)


@pytest.fixture
def monitor(app, tmp_path, monkeypatch):
    controller = AppController(DataRepository(offline=True), settings=AppSettings(),
                               settings_path=tmp_path / "设置.json", db_path=tmp_path / "战绩.db",
                               icon_dir=tmp_path / "图标")
    window = QWidget()
    monitor = HudMonitor(controller, window)
    game = Mock(return_value=(1, GAME, True))
    monkeypatch.setattr(window_tracker, "find_lol_game_window", game)
    monkeypatch.setattr(window_tracker, "get_cursor_pos", lambda: None)
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", lambda key: False)
    pending = []
    monkeypatch.setattr(controller.tasks, "submit", lambda group, work, done: pending.append((group, work, done)))
    controller._apply_snapshot(MatchSnapshot("InProgress"))
    try:
        yield monitor, game, pending
    finally:
        monitor.close()
        controller.shutdown()
        window.close()


def test_hold_corner_dock_and_foreground_only(monitor, monkeypatch):
    watcher, game, pending = monitor
    c = watcher.controller
    c.set_hud_preference("hud_auto_scan", False)
    assert watcher.timer.interval() == 200
    held = Mock(return_value=True)
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", held)
    watcher.tick()
    held.assert_called_once_with(0x70)
    assert watcher.hud.drawer.isVisible()
    held.return_value = False
    watcher.tick()
    assert not watcher.hud.isVisible()
    monkeypatch.setattr(window_tracker, "get_cursor_pos", lambda: (799, 1))
    watcher.tick()
    assert watcher.hud.drawer.isVisible()
    game.return_value = (1, GAME, False)
    watcher.tick()
    assert not watcher.hud.isVisible() and not pending
    c._apply_snapshot(MatchSnapshot("ChampSelect"))
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: (2, GAME, True))
    dock = Mock()
    monkeypatch.setattr(watcher.hud, "dock", dock)
    watcher.tick()
    dock.assert_called_once_with(GAME)
    c.set_hud_preference("dock_to_client", False)
    assert not watcher.timer.isActive()


def test_preview_isolated_from_scan_and_picks(monitor, app):
    watcher, game, pending = monitor
    c = watcher.controller
    c.set_candidates((1001, 1002, 1048))
    before = (c.card_slots, c.hero_id, c.picked_ids, c.live_match, c.simulator.random.getstate())
    watcher.tick()
    _, _, done = pending.pop()
    watcher.preview_hud(GAME)
    done(HudScanResult(False, cleared=True), None)
    assert watcher.preview_timer.isActive() and watcher.preview_timer.interval() == 5000
    assert not watcher.timer.isActive() and not watcher.peek_timer.isActive()
    for position in ("above", "inside_top", "below"):
        c.set_hud_preference("hud_label_position", position)
        app.processEvents()
        drawer = watcher.hud.drawer
        assert drawer.isVisible() and drawer.linked and drawer.counters
        for card in watcher.hud.labels:
            assert card.isVisible() and not card.geometry().intersects(drawer.geometry())
    assert before == (c.card_slots, c.hero_id, c.picked_ids, c.live_match, c.simulator.random.getstate())
    watcher.preview_timer.timeout.emit()
    assert watcher.timer.isActive() and not watcher.hud.isVisible()
    watcher.preview_hud()
    watcher.preview_hud()
    assert not watcher.preview_timer.isActive() and not watcher.hud.isVisible()
    watcher.preview_hud()
    watcher.pause(True)
    assert not watcher.preview_timer.isActive() and not watcher.hud.isVisible() and not watcher.timer.isActive()


def test_drawer_renders_disk_cache_and_async_icons(monitor, tmp_path, app):
    watcher, game, pending = monitor
    c = watcher.controller
    hero = c.repo.list_heroes()[0]
    image = QPixmap(48, 48)
    image.fill(QColor("#9535D2"))
    path = c.icons._target("heroes", hero.hero_id, hero.icon_url)
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path))
    watcher.preview_hud(GAME)
    drawer = watcher.hud.drawer
    assert ("hero", hero.hero_id) in drawer.pixmaps
    assert drawer.grab().toImage().pixelColor(29, 28).name() == "#9535d2"
    ident = drawer.core[0]
    assert ("item", ident) not in drawer.pixmaps
    c.icon_ready.emit("item", ident, str(path))
    assert ("item", ident) in drawer.pixmaps
    assert drawer.grab().toImage().pixelColor(58, 72).name() == "#9535d2"


def test_visible_drawer_reloads_icons_after_sync(monitor, tmp_path, monkeypatch):
    watcher, _, pending = monitor
    c, drawer = watcher.controller, watcher.hud.drawer
    c.offline = False
    c.build_advice = BuildAdvice(c.hero_id, ())
    watcher.hud.peek(GAME, True)
    assert drawer.isVisible()
    group, _, stale = pending.pop()
    assert group == "icons"
    c._publish_snapshot(c.repo.snapshot)
    group, _, current = pending.pop()
    assert group == "icons"
    path = tmp_path / "英雄.png"
    image = QPixmap(48, 48)
    image.fill(QColor("#9535D2"))
    assert image.save(str(path))
    update = Mock(wraps=drawer.update)
    monkeypatch.setattr(drawer, "update", update)
    stale(path, None)
    assert not drawer.pixmaps
    current(path, None)
    update.assert_called_once_with()
    assert drawer.grab().toImage().pixelColor(29, 28).name() == "#9535d2"
    watcher.hud.hide()
    c._publish_snapshot(c.repo.snapshot)
    assert not pending


def test_small_game_and_tight_title_calibration_keep_hud_legible(monitor):
    watcher, _, _ = monitor
    s = watcher.controller.settings
    s.hud_label_position = "below"
    s.card_title_regions = [(x + .065, y, .06, h) for x, y, _, h in s.card_title_regions]
    watcher.preview_hud(WindowRect(0, 0, 960, 540))
    drawer = watcher.hud.drawer
    assert drawer.isVisible() and 230 < drawer.width() < 308
    for panel in watcher.hud.labels:
        assert panel.isVisible() and panel.width() > 150
        assert not panel.geometry().intersects(drawer.geometry())


def test_hud_ocr_queue_ownership_and_late_results(monitor, monkeypatch):
    watcher, game, pending = monitor
    c = watcher.controller
    ids = (1002, 1001, 1048)
    cards = tuple(DetectedHudCard(i, aid, "", 1, c.settings.card_title_regions[i]) for i, aid in enumerate(ids))
    scan = Mock(return_value=HudScanResult(True, cards))
    monkeypatch.setattr("hextech_aram.ui.hud_monitor.GameAugmentScanner.scan_frame", scan)

    def submit_one():
        watcher.tick()
        watcher.tick()
        assert len(pending) == 1 and watcher.busy
        group, work, done = pending.pop()
        assert group == "ocr"
        return work, done

    work, done = submit_one()
    game.return_value = (1, GAME, False)
    done(work(), None)
    scan.assert_not_called()
    assert not watcher.hud.isVisible()

    game.return_value = (1, GAME, True)
    work, done = submit_one()
    done(work(), None)
    assert c.card_slots == ids and watcher.hud.isVisible()
    work, done = submit_one()
    done(HudScanResult(False, cleared=True), None)
    assert not c.candidate_ids and not watcher.hud.isVisible()

    work, done = submit_one()
    c.set_candidates([1133])
    done(work(), None)
    assert not watcher.hud.isVisible() and c.candidate_ids == (1133,)
    work, done = submit_one()
    done(work(), None)
    assert watcher.hud.isVisible() and c.candidate_ids == (1133,)
    work, done = submit_one()
    result = work()
    watcher.pause(True)
    done(result, None)
    assert not watcher.hud.isVisible() and c.candidate_ids == (1133,)

    watcher.pause(False)
    work, done = submit_one()
    result = work()
    c._apply_snapshot(MatchSnapshot("InProgress", game_generation=1))
    done(result, None)
    assert not watcher.hud.isVisible() and not c.candidate_ids
    work, done = submit_one()
    result = work()
    c.set_hud_preference("hud_auto_scan", False)
    done(result, None)
    assert not watcher.hud.isVisible() and not c.candidate_ids
