"""局内识别的异步边界、混合 DPI 及窗口定位回归。全程使用离屏窗口。"""

import os
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMargins, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from hextech_aram.config import DEFAULT_CARD_TITLE_REGIONS, AppSettings
from hextech_aram.data.repository import DataRepository
from hextech_aram.models import DetectedHudCard
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import AugmentMatcher, GameAugmentScanner, HudScanResult, game_scanner
from hextech_aram.ocr.game_scanner import title_regions_for
from hextech_aram.ocr.winrt_ocr import region_boxes
from hextech_aram.ui import game_hud
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.hud_monitor import HudMonitor, _in_corner
from hextech_aram.ui.region_calibrator import RegionCalibrator
from hextech_aram.ui.theme import TitleBar

GAME = WindowRect(0, 0, 800, 600)
IDS = (1002, 1001, 1048)
REFRESH = (1002, 1133, 1048)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def monitor(app, tmp_path, monkeypatch):
    controller = AppController(DataRepository(offline=True), settings=AppSettings(),
                               settings_path=tmp_path / "settings.json", db_path=tmp_path / "history.db",
                               icon_dir=tmp_path / "icons")
    window = QWidget()
    watcher = HudMonitor(controller, window)
    game = Mock(return_value=(1, GAME, True))
    monkeypatch.setattr(window_tracker, "find_lol_game_window", game)
    monkeypatch.setattr(window_tracker, "get_cursor_pos", lambda: None)
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", lambda key: False)
    pending = []
    monkeypatch.setattr(controller.tasks, "submit", lambda group, work, done: pending.append(done))
    controller._apply_snapshot(MatchSnapshot("InProgress"))
    try:
        yield watcher, game, pending
    finally:
        watcher.close()
        controller.shutdown()
        window.close()


def _hit(ids=IDS):
    return HudScanResult(True, tuple(DetectedHudCard(i, aid, "", 1, DEFAULT_CARD_TITLE_REGIONS[i])
                                     for i, aid in enumerate(ids)))


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("failure", ["error", "late_error", "disable"])
def test_scan_failure_and_disable_cannot_resurrect_old_cards(monitor, failure, manual):
    watcher, game, pending = monitor
    c = watcher.controller
    watcher.tick()
    pending.pop()(_hit(), None)
    assert c.candidate_ids == IDS and watcher.hud.isVisible()
    watcher.tick()
    if manual:
        c.set_candidates((1133,))
    if failure != "error":
        game.return_value = (1, GAME, False)
        watcher.tick()
        assert watcher._last_cards and not watcher.hud.isVisible()
    if failure == "disable":
        c.set_hud_preference("hud_auto_scan", False)
        assert not watcher._last_cards
        pending.pop()(_hit(REFRESH), None)
    else:
        pending.pop()(None, RuntimeError("OCR 失败"))
    game.return_value = (1, GAME, True)
    for _ in range(3):
        watcher.tick()
        assert not watcher._last_cards and not watcher.hud.isVisible() and not pending
        assert c.candidate_ids == ((1133,) if manual else ())
    if failure == "disable":
        c.set_hud_preference("hud_auto_scan", True)
    watcher._retry_at = 0
    watcher.tick()
    assert not watcher.hud.isVisible()
    pending.pop()(_hit(REFRESH), None)
    assert watcher.hud.isVisible() and c.candidate_ids == ((1133,) if manual else REFRESH)


def test_dim_static_titles_reprobe_after_miss_but_reuse_positive_frames(monitor, monkeypatch):
    watcher, _, _ = monitor
    clock = Mock(return_value=10.)
    monkeypatch.setattr(game_scanner, "monotonic", clock)
    engine = Mock(spec=["recognize_cards_fast"])
    engine.recognize_cards_fast.side_effect = [["", "", ""], ["尖端发明家", "泰坦的坚决", "珠光护手"]]
    scanner = GameAugmentScanner(engine, watcher.controller.matcher)

    def image(brightness):
        frame = Image.new("L", (800, 600))
        draw = ImageDraw.Draw(frame)
        for left, y, _, _ in region_boxes(frame.size, DEFAULT_CARD_TITLE_REGIONS):
            for x in range(left + 12, left + 112, 7):
                draw.rectangle((x, y + 15, x + 3, y + 34), fill=brightness)
        return frame

    assert not scanner.scan_frame(image(65)).active
    clock.return_value = 11.
    bright = image(86)  # 越过亮度预筛阈值，仍低于指纹差分阈值。
    assert scanner.scan_frame(bright).reused
    engine.recognize_cards_fast.assert_not_called()
    clock.return_value = 11.3
    assert not scanner.scan_frame(bright).active
    assert engine.recognize_cards_fast.call_count == 1
    clock.return_value = 12.6
    hit = scanner.scan_frame(bright)
    assert hit.active and not hit.reused
    clock.return_value = 99.
    still = scanner.scan_frame(bright)
    assert still.active and still.reused and still.cards == hit.cards
    assert engine.recognize_cards_fast.call_count == 2


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("transition", ["same", "new_match", "manual"])
def test_failed_legacy_or_f8_ocr_invalidates_only_its_own_game(monitor, automatic, transition):
    watcher, _, pending = monitor
    c = watcher.controller
    watcher.tick()
    pending.pop()(_hit(), None)
    c.settings.auto_ocr = True
    c.request_ocr("frame.png", automatic=automatic)
    if transition == "new_match":
        c._apply_snapshot(MatchSnapshot("InProgress", game_generation=2))
        c.set_candidates(REFRESH, automatic=True)
    elif transition == "manual":
        c.set_candidates((1133,))
    pending.pop()(None, RuntimeError("识别异常"))
    if transition == "new_match":
        assert c.candidate_ids == REFRESH
    else:
        assert not watcher.hud.isVisible() and not watcher._last_cards
        assert c.candidate_ids == ((1133,) if transition == "manual" else ())


def test_data_sync_keeps_auto_ownership_and_rejects_old_matcher(monitor):
    watcher, _, pending = monitor
    c = watcher.controller
    generation = c._candidate_generation
    watcher.tick()
    pending.pop()(_hit(), None)
    watcher.tick()
    matcher = AugmentMatcher(list(c.repo.bundle.augments.values()))
    c._publish_snapshot(replace(c.repo.snapshot, matcher=matcher))
    pending.pop()(HudScanResult(False, cleared=True), None)
    assert c.card_slots == IDS and c._candidate_generation == generation
    watcher.tick()
    pending.pop()(_hit(REFRESH), None)
    assert c.card_slots == REFRESH and c._candidate_generation == generation
    c._publish_snapshot(c.repo.snapshot)
    watcher.tick()
    pending.pop()(HudScanResult(False, cleared=True), None)
    assert not c.candidate_ids and not watcher.hud.isVisible()


@pytest.mark.parametrize("inactive", [None, (1, GAME, False)])
def test_alt_tab_hides_only_and_restores_before_first_frame(monitor, inactive):
    watcher, game, pending = monitor
    c = watcher.controller
    watcher.tick()
    pending.pop()(_hit(), None)
    watcher.tick()
    game.return_value = inactive
    watcher._peek_tick()
    watcher.tick()
    assert c.card_slots == IDS and not watcher.hud.isVisible()
    game.return_value = (1, GAME, True)
    watcher.tick()
    assert c.card_slots == IDS and watcher.hud.isVisible()
    pending.pop()(_hit(REFRESH), None)  # 失焦前的延迟帧
    assert c.card_slots == IDS
    watcher.tick()
    pending.pop()(HudScanResult(False), None)
    assert c.card_slots == IDS and watcher.hud.isVisible()
    watcher.tick()
    pending.pop()(HudScanResult(False, reused=True), None)
    assert not c.candidate_ids and not watcher.hud.isVisible()


@pytest.mark.parametrize("status", [{"is_loading": True}, {"identity_unconfirmed": True}])
def test_loading_and_manual_edit_during_auto_scan(monitor, status):
    watcher, _, pending = monitor
    c = watcher.controller
    watcher.tick()
    pending.pop()(_hit(), None)
    c._apply_snapshot(MatchSnapshot("Disconnected"))
    watcher.tick()
    assert not pending and not watcher.hud.isVisible() and c.card_slots == IDS
    c._apply_snapshot(MatchSnapshot("InProgress", **status))
    watcher.tick()
    assert not pending and not watcher.hud.isVisible() and not c.candidate_ids and not watcher._last_cards
    c._apply_snapshot(MatchSnapshot("InProgress"))
    watcher.tick()
    c.set_candidates((1133,))
    pending.pop()(_hit(REFRESH), None)
    watcher.tick()
    pending.pop()(HudScanResult(False, cleared=True), None)
    assert c.candidate_ids == (1133,) and not watcher.hud.isVisible()


@pytest.mark.parametrize("manual", [False, True])
def test_legacy_scan_hands_off_to_hud_unless_f8_takes_over(monitor, manual):
    watcher, _, pending = monitor
    c = watcher.controller
    c.settings.auto_ocr = True
    generation = c._candidate_generation
    matches = c.matcher.match_card_texts(["尖端发明家", "泰坦的坚决", "珠光护手"])
    c.request_ocr("frame.png", automatic=True)
    if manual:
        c.request_ocr()  # F8 接管正在识别的同一帧。
    pending.pop()(matches, None)
    original = c.card_slots
    assert all(original) and c._candidate_generation == generation + int(manual)
    c._publish_snapshot(c.repo.snapshot)
    for _ in range(2):
        watcher.tick()
        pending.pop()(HudScanResult(False), None)
    assert c.card_slots == (original if manual else (None,) * 3)


def test_dock_respects_drag_until_client_moves_or_phase_changes(monitor, monkeypatch):
    watcher, _, _ = monitor
    c = watcher.controller
    client = Mock(return_value=(2, GAME, True))
    monkeypatch.setattr(window_tracker, "find_lol_client_window", client)
    dock = Mock()
    monkeypatch.setattr(watcher.hud, "dock", dock)
    window = watcher.hud.main_window
    bar = window.bar = TitleBar(window)
    bar.drag_finished.connect(watcher.mark_manual_position)
    window.show()
    c._apply_snapshot(MatchSnapshot("Lobby"))
    QTest.mousePress(bar, Qt.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(bar, QPoint(25, 30))
    watcher.tick()
    QTest.mouseRelease(bar, Qt.LeftButton, pos=QPoint(25, 30))
    client.return_value = (2, replace(GAME, left=2), True)
    watcher.tick()
    watcher.tick()
    dock.assert_not_called()
    moved = replace(GAME, left=80)
    client.return_value = (2, moved, True)
    watcher.tick()
    dock.assert_called_once_with(moved)
    watcher.mark_manual_position()
    watcher.tick()
    c._apply_snapshot(MatchSnapshot("ChampSelect"))
    watcher.tick()
    assert dock.call_count == 2


def test_dock_uses_left_side_and_stays_inside_available_geometry(monitor, monkeypatch):
    watcher, _, _ = monitor
    margins = QMargins(16, 16, 16, 16)
    frame = QRect(0, 0, 700, 700).marginsAdded(margins)
    window = Mock(frameGeometry=lambda: QRect(frame), move=Mock(side_effect=frame.moveTopLeft))
    window.contentsMargins.return_value = margins
    window.isVisible.return_value = True
    window.isMaximized.return_value = window.isMinimized.return_value = window.isFullScreen.return_value = False
    watcher.hud.main_window = window
    available = QRect(-1920, 0, 1920, 1040)
    client = QRect(-1050, 410, 1000, 600)
    monkeypatch.setattr(game_hud, "_desktop_area", lambda rect: (client, available))
    watcher.hud.dock(GAME)
    window.move.assert_called_once_with(QPoint(-1768, 324))
    panel = frame.marginsRemoved(margins)
    assert available.contains(panel) and panel.right() == client.left() - 3
    assert window.setMask.call_args.args[0].boundingRect().right() + frame.left() == panel.right()


@pytest.mark.parametrize(("ratio", "side"), [(1.25, 60), (1.5, 72)])
def test_corner_physical_pixels_on_scaled_secondary_screen(app, monkeypatch, ratio, side):
    screen = Mock(geometry=lambda: QRect(-2560, 0, 1600, 900), devicePixelRatio=lambda: ratio)
    monkeypatch.setattr(game_hud, "QGuiApplication", SimpleNamespace(screens=lambda: [screen]))
    rect = WindowRect(-2400, 90, 1280, 720)
    for position, x, direction in (("top_left", -2400, 1), ("top_right", -1121, -1)):
        edge = x + direction * (side - 1)
        assert _in_corner(rect, position, (edge, 90 + side - 1))
        assert not _in_corner(rect, position, (edge + direction, 90))
        assert not _in_corner(rect, position, (edge, 90 + side))


def test_ultrawide_scanner_and_hud_use_same_centered_title_boxes(monitor, monkeypatch):
    watcher, _, _ = monitor
    rect = WindowRect(-2560, 0, 2560, 1080)
    game = QRect(-2560, 0, 2560, 1080)
    monkeypatch.setattr(game_hud, "_desktop_area", lambda rect: (game, game))
    capture = Mock(side_effect=lambda area: Image.new("RGB", (area.width, area.height)))
    monkeypatch.setattr(game_scanner, "capture_screen", capture)
    ocr = Mock(spec=["recognize_cards_fast"])
    ocr.recognize_cards_fast.return_value = ["尖端发明家", "泰坦的坚决", "珠光护手"]
    scanner = GameAugmentScanner(ocr, watcher.controller.matcher)
    hit = scanner.scan_frame(rect, force=True)
    assert hit.active
    regions = tuple(card.rect_ratio for card in hit.cards)
    reference = region_boxes((1920, 1080), DEFAULT_CARD_TITLE_REGIONS)
    expected = [(320 + x, y, 320 + right, bottom) for x, y, right, bottom in reference]
    assert region_boxes((2560, 1080), regions) == expected
    left, top, _, bottom = expected[0]
    capture.assert_called_once_with(WindowRect(-2560 + left, top, expected[-1][2] - left, bottom - top))
    watcher.hud.update_cards(rect, hit.cards, [])
    for panel, (x, _, right, _) in zip(watcher.hud.labels, expected):
        assert abs(panel.geometry().center().x() - (-2560 + (x + right) / 2)) <= 1
    custom = ((.1, .4, .18, .08), *DEFAULT_CARD_TITLE_REGIONS[1:])
    assert title_regions_for(2560, 1080, custom) == custom
    assert title_regions_for(1850, 1000, DEFAULT_CARD_TITLE_REGIONS) == DEFAULT_CARD_TITLE_REGIONS


def test_calibrator_uses_game_client_and_preserves_adaptive_defaults(app, monkeypatch):
    screen = Mock(geometry=lambda: QRect(-3440, 0, 2293, 960), devicePixelRatio=lambda: 1.5,
                  availableGeometry=lambda: QRect(-3440, 0, 2293, 920))
    monkeypatch.setattr(game_hud, "QGuiApplication", SimpleNamespace(screens=lambda: [screen]))
    game = Mock(return_value=(1, WindowRect(-3140, 120, 2520, 1080), False))
    monkeypatch.setattr(window_tracker, "find_lol_game_window", game)
    c = Mock(settings=AppSettings())
    dialog = RegionCalibrator(c, titles=True)
    assert dialog.geometry() == QRect(-3240, 80, 1680, 720)
    assert "已对齐 LOL 游戏窗口" in [item.text() for item in dialog.toolbar.findChildren(QLabel)]
    assert dialog.card_rect(0).left() == pytest.approx(200 + .232 * 1280)
    assert not dialog.grab().isNull()
    dialog.regions[0] = (.1, .4, .18, .08)
    dialog.reset_regions()
    dialog.accept()
    c.set_title_regions.assert_called_once_with(DEFAULT_CARD_TITLE_REGIONS)
    game.return_value = None
    fallback = RegionCalibrator(c, titles=True)
    assert fallback.geometry() == app.primaryScreen().geometry()
    assert "未检测到游戏窗口，当前按主屏预览" in [item.text() for item in fallback.toolbar.findChildren(QLabel)]
    fallback.reject()
