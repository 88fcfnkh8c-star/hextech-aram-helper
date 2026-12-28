"""离屏验证局内贴片、出装预览和客户端吸附，避免访问真实桌面。"""

import ctypes
import os
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock, call

import mss
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMargins, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QWidget

from hextech_aram.config import DEFAULT_OCR_REGIONS, AppSettings
from hextech_aram.data.repository import DataRepository
from hextech_aram.models import AugmentRecommendation, BuildAdvice, DetectedHudCard
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr import HudScanResult
from hextech_aram.ocr.game_scanner import card_regions_for, probe_regions_for, title_regions_for
from hextech_aram.ui import game_hud
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.hud_monitor import HudMonitor, _in_corner
from hextech_aram.ui.overlay_window import OverlayWindow
from hextech_aram.ui.theme import apply_theme

GAME = WindowRect(0, 0, 800, 600)


def _three_labels(hud):
    assert len(hud.labels) == 4 and not hud.labels[3].isVisible()
    return hud.labels[:3]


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
                                 icon_ready=Mock(), data_changed=Mock(), live_changed=Mock(), request_icon=lambda *_: None)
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
                                  tier="S", tier_cn="猛"),
            AugmentRecommendation(2, .45, smoothed_win_rate=.45, games=2300, action_label="建议重随",
                                  tier="D", tier_cn="逃")]
    tops = []
    for position, mode in zip(("above", "inside_top", "below"), ("transparent", "translucent", "solid")):
        settings.hud_label_position, settings.hud_background_mode = position, mode
        hud.update_cards(GAME, cards, recs)
        app.processEvents()
        assert hud.isVisible()
        for i, panel in enumerate(_three_labels(hud)):
            assert panel.isVisible() and panel.mode == mode
            alpha = panel.grab().toImage().pixelColor(12, 4).alpha()
            assert alpha == {"transparent": 188, "translucent": 219, "solid": 250}[mode]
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
        assert all(s in hud.labels[2].rows[0][0] for s in ("首选", "猛", "54.0%"))
        assert [label.action for label in _three_labels(hud)] == ["快换掉", "…瞅瞅看", "就选它"]
    assert tops[0] < tops[1] < tops[2]
    settings.hud_overlay_enabled = False
    hud.update_cards(GAME, cards, recs)
    assert not hud.isVisible()


@pytest.mark.parametrize(("width", "height", "dy"), [
    (2560, 1440, 0.), (1920, 1080, -.04), (2560, 1080, .04),
])
def test_hud_follows_actual_title_lines_and_avoids_reroll(hud, width, height, dy):
    rect = WindowRect(-width, 70, width, height)
    centers = [width / 2 + (x - .5) * height * 16 / 9 for x in (.315, .500, .685)]
    cards = tuple(DetectedHudCard(i, None, "", 0, (cx / width - .025, .392 + dy, .05, .016))
                  for i, cx in enumerate(centers))
    top = rect.top + round((.167 + dy) * height)
    bottom = rect.top + round((.638 + dy) * height)
    reroll_bottom = rect.top + round((.713 + dy) * height)
    for mode in ("above", "inside_top", "below"):
        hud.controller.settings.hud_label_position = mode
        hud.update_cards(rect, cards, [])
        for label, cx in zip(hud.labels, centers):
            box = label.geometry()
            assert label.isVisible() and abs(box.center().x() - (rect.left + cx)) <= 1.5
            if mode == "above":
                assert box.bottom() == top - 7
            elif mode == "inside_top":
                assert box.top() == top + 6 and box.bottom() < rect.top + (.392 + dy) * height
            else:
                assert box.top() == reroll_bottom + 6 and box.top() > bottom


@pytest.mark.parametrize("width,height", [(1280, 720), (1920, 1080), (2560, 1440), (3440, 1440)])
@pytest.mark.parametrize("dpr", [1., 1.25, 1.5, 1.75])
def test_footer_tag_fits_between_description_and_dice_at_physical_dpi(hud, monkeypatch, width, height, dpr):
    area = QRect(-width, 40, round(width / dpr), round(height / dpr))
    screen = SimpleNamespace(geometry=lambda: area, devicePixelRatio=lambda: dpr)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    rect, game = WindowRect(-width, 40, width, height), QRect(-width, 40, width, height)
    settings = hud.controller.settings
    assert settings.hud_label_position == "inside_bottom"
    titles = title_regions_for(width, height, settings.card_title_regions)
    probes = probe_regions_for(width, height, settings.card_title_regions)
    frames = card_regions_for(width, height, DEFAULT_OCR_REGIONS)
    cards = tuple(DetectedHudCard(i, i + 1, "", 1, region) for i, region in enumerate(titles))
    recs = [AugmentRecommendation(i, .54, smoothed_win_rate=.62, delta_win_rate=.114, games=700,
                                  action_label="首选", tier="S+", tier_cn="夯") for i in (1, 2, 3)]
    hud.update_cards(rect, cards, recs)
    for i, label in enumerate(_three_labels(hud)):
        assert label.isVisible() and not label.grab().isNull()
        box = game_hud._physical_box(label.frameGeometry(), screen)
        frame = game_hud._title_rect(game, frames[i])
        assert frame.contains(box) and abs(box.center().x() - frame.center().x()) <= 2
        inner = round(.148 * min(width, 16 * height / 9))
        assert 0 <= min(round(232 * dpr), inner) - box.width() <= 2
        assert (box.top() - game.top()) / height > .525
        assert (box.bottom() - game.top()) / height < .635
        assert not box.intersects(game_hud._title_rect(game, (0., .675, 1., .038)))
        assert abs(box.bottom() - game.top() - round(.624 * height)) <= 2
        assert not box.intersects(game_hud._title_rect(game, probes[i]))
        assert not box.intersects(game_hud._title_rect(game, titles[i]))
        assert 66 <= box.height() <= round(68 * dpr)


def test_footer_follows_narrow_ocr_titles_and_avoids_wide_scan_band(hud):
    shifts = (-.04, 0., .04)
    cards = tuple(DetectedHudCard(i, None, "", 0, (center - .02, .39 + shift, .04, .02))
                  for i, (center, shift) in enumerate(zip((.315, .5, .685), shifts)))
    hud.update_cards(WindowRect(0, 0, 1280, 720), cards, [])
    for panel, shift in zip(hud.labels, shifts):
        box = panel.geometry()
        assert panel.isVisible() and box.width() == round(.148 * 1280)
        assert box.bottom() == round((.624 + shift) * 720)
        assert box.top() > max(.525 + shift, .50) * 720


def test_known_untracked_displays_official_name_only_on_confident_hits(hud, monkeypatch):
    rendered = []
    monkeypatch.setattr(game_hud._CardTagPanel, "_text",
                        lambda self, p, rect, text, *args, **kwargs: rendered.append(text))
    cards = tuple(DetectedHudCard(i, None, name, conf, hud.controller.settings.card_title_regions[i])
                  for i, (name, conf) in enumerate((("心灵净化", 1), ("误识别", .65), ("", 0))))
    hud.update_cards(GAME, cards, [])
    hud.labels[0].grab()
    assert {"神秘卡", "心灵净化", "暂无统计 · 先当盲盒瞅瞅~"} <= set(rendered)
    assert hud.labels[0].icon_kind == "mystery"
    assert "心灵净化" in hud.labels[0].accessibleName()
    for panel in _three_labels(hud)[1:]:
        assert "待识别" in panel.accessibleName() and "误识别" not in panel.accessibleName()


def test_visible_rects_exclude_only_visible_panels_with_physical_dpi(hud, monkeypatch):
    panel = hud.main_window.overlay = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
    screen = Mock(geometry=lambda: QRect(-1920, 0, 1280, 720), devicePixelRatio=lambda: 1.5)
    monkeypatch.setattr(panel, "screen", lambda: screen)
    panel.setGeometry(-1720, 100, 140, 210)
    hud.main_window.show()  # 游戏后方的普通主窗不能导致整局误排除。
    panel.show()
    try:
        assert hud.visible_rects() == (WindowRect(-1620, 150, 210, 315),)
        hud.update_cards(GAME, (DetectedHudCard(1, None, "", 0, (.47, .39, .06, .02)),), [])
        hud.peek(GAME, True)
        panel.hide()
        assert hud.visible_rects() == tuple(WindowRect(*p.frameGeometry().getRect()) for p in
                                            (hud.labels[1], hud.drawer))
        hud.hide()
        assert not hud.visible_rects()
    finally:
        panel.close()


def test_card_names_and_badges_fit_at_default_and_reduced_width(hud, monkeypatch):
    hud.controller.settings.hud_label_position = "above"
    names = {1: "战争交响乐", 2: "弹跳蜜蜂", 3: "战争交响乐"}
    hud.controller.repo.get_augment.side_effect = lambda ident: SimpleNamespace(name=names[ident])
    cards = tuple(DetectedHudCard(i, i + 1, "", 1, region)
                  for i, region in enumerate(hud.controller.settings.card_title_regions))
    recs = [AugmentRecommendation(i, .54, smoothed_win_rate=.62, delta_win_rate=.114, games=700,
                                  action_label=action, tier=tier, tier_cn=cn,
                                  linked_items=(SimpleNamespace(name="收集者"),) if i == 1 else ())
            for i, (action, tier, cn) in enumerate((("首选", "S+", "夯"), ("可选", "A", "香"),
                                                    ("建议重随", "D", "逃")), 1)]
    rendered = {}
    draw = game_hud._Panel._text

    def record(panel, painter, rect, text, *args, **kwargs):
        draw(panel, painter, rect, text, *args, **kwargs)
        rendered[text] = painter.fontMetrics().elidedText(text, Qt.ElideRight, rect.width())

    monkeypatch.setattr(game_hud._CardTagPanel, "_text", record)
    for width, expected in ((1920, (240, 240, 240)), (1080, (193, 193, 194)), (800, (142, 142, 142))):
        hud.update_cards(WindowRect(0, 0, width, 600), cards, recs)
        for i, panel in enumerate(_three_labels(hud)):
            assert panel.isVisible() and panel.width() == expected[i] and panel.height() == 68
            if i:
                assert panel.x() > hud.labels[i - 1].geometry().right()
            rendered.clear()
            panel.grab()
            for text in (names[i + 1], panel.action, panel.tier, panel.rate, panel.delta):
                assert rendered[text] == text
            if i == 0:
                assert rendered["联动·收集者"] == "联动·收集者"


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
    for i, label in enumerate(_three_labels(hud)):
        anchor = game_hud._title_rect(QRect(-760, 60, 1760, 960), cards[i].rect_ratio).center().x()
        expected = -2400 + (anchor + 2400) / 1.5 if i == 0 else anchor
        assert label.isVisible() and abs(label.geometry().center().x() - expected) <= 1
        assert label.y() == (73 if i == 0 else 146)
    settings.corner_position = "top_left"
    hud.peek(rect, True)
    # 新卡框上沿更高，左上角会遮挡第一张贴片，因此抽屉落在左下角。
    assert hud.drawer.geometry() == QRect(-1295, 610, 308, 58)
    settings.corner_position = "top_right"
    hud.peek(rect, True)
    assert hud.drawer.geometry() == QRect(680, 72, 308, 58)


@pytest.fixture
def vertical_monitors(monkeypatch):
    screens = [
        Mock(geometry=lambda: QRect(0, -1620, 1280, 1080), devicePixelRatio=lambda: 1.5),
        Mock(geometry=lambda: QRect(0, 0, 1920, 1080), devicePixelRatio=lambda: 1.),
    ]
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: screens, platformName=lambda: "offscreen"))


@pytest.mark.parametrize("rect,expected", [
    # 540p 安全区只容得下 51 个物理像素，中心分别在拼接线下方和上方 5px。
    (WindowRect(0, -307, 960, 540), QRect(409, -20, 142, 51)),
    (WindowRect(0, -317, 960, 540), QRect(273, -560, 94, 34)),
    # 完整高度的贴片也没有 6 DIP 外间距，中心在下屏 y=2。
    (WindowRect(0, -638, 1920, 1080), QRect(845, -31, 232, 68)),
])
def test_footer_uses_fitted_center_across_vertical_monitors(hud, vertical_monitors, rect, expected):
    settings = hud.controller.settings
    settings.hud_label_position = "inside_bottom"
    card = DetectedHudCard(1, None, "", 0, settings.card_title_regions[1])
    hud.update_cards(rect, (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].geometry() == expected


def test_vertical_monitor_split_uses_the_chosen_label_edge(hud, vertical_monitors):
    settings = hud.controller.settings
    rect = WindowRect(0, -500, 1920, 1400)
    card = DetectedHudCard(1, None, "", 0, settings.card_title_regions[1])
    settings.hud_label_position = "above"
    hud.update_cards(rect, (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == -791
    settings.hud_label_position = "below"
    hud.update_cards(rect, (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == 504
    # 卡片上边缘在下屏 y=10，而贴片本身在上屏，应采用上屏缩放。
    settings.hud_label_position = "above"
    hud.update_cards(WindowRect(0, -224, 1920, 1400), (card,), [])
    assert hud.labels[1].isVisible() and hud.labels[1].y() == -607
    # 左上角在上屏，但抽屉中心仍在下屏。
    settings.corner_position = "top_left"
    hud.peek(WindowRect(0, -10, 1920, 1080), True)
    assert hud.drawer.geometry() == QRect(12, 2, 308, 58)


@pytest.fixture
def native_api(monkeypatch):
    api = Mock()
    api.SetWindowPos.return_value = 1
    monkeypatch.setattr(game_hud, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(game_hud.QGuiApplication, "platformName", lambda: "windows")
    monkeypatch.setattr(game_hud.ctypes, "WinDLL", lambda name: api, raising=False)
    game_hud._user32.cache_clear()
    try:
        yield api
    finally:
        game_hud._user32.cache_clear()


def test_native_passthrough_preserves_qt_flags(native_api):
    api = native_api
    hwnd = 0x100000123
    initial = 0x00000080
    expected = initial | 0x08080028
    api.GetWindowLongW.side_effect = [initial, expected, initial, initial]
    assert game_hud._native_passthrough(hwnd)
    assert api.GetWindowLongW.argtypes == [wintypes.HWND, ctypes.c_int]
    assert api.SetWindowLongW.argtypes == [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    assert api.GetWindowLongW.restype == api.SetWindowLongW.restype == wintypes.LONG
    assert api.SetWindowPos.argtypes == [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, wintypes.UINT]
    assert api.SetWindowPos.restype == wintypes.BOOL
    assert api.mock_calls == [
        call.GetWindowLongW(hwnd, -20), call.SetWindowLongW(hwnd, -20, expected),
        call.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x33), call.GetWindowLongW(hwnd, -20),
    ]
    assert not game_hud._native_passthrough(hwnd)


def test_topmost_reasserts_without_activation_or_style_change(native_api):
    hwnd = 0x123456789
    widget = Mock(winId=Mock(return_value=hwnd))
    for changed in (False, False, True):
        assert game_hud.ensure_topmost(widget, frame_changed=changed)
    assert native_api.mock_calls == [call.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)
                                     for flags in (0x13, 0x13, 0x33)]
    assert widget.mock_calls == [call.winId()] * 3


@pytest.mark.parametrize(("system", "backend"), [("win32", "offscreen"), ("linux", "windows")])
def test_native_calls_only_for_windows_plugin(monkeypatch, system, backend):
    api, widget = Mock(), Mock()
    monkeypatch.setattr(game_hud, "sys", SimpleNamespace(platform=system))
    monkeypatch.setattr(game_hud.QGuiApplication, "platformName", lambda: backend)
    monkeypatch.setattr(game_hud, "_user32", api)
    game_hud._native_passthrough(1)
    game_hud.ensure_topmost(widget)
    api.assert_not_called()
    widget.winId.assert_not_called()


def test_show_and_reassert_only_visible_panels(hud, monkeypatch):
    visible = []

    def record(panel):
        visible.append((panel, panel.isVisible()))
        return True

    monkeypatch.setattr(game_hud, "ensure_topmost", record)
    card = DetectedHudCard(1, None, "", 0, hud.controller.settings.card_title_regions[1])
    hud.update_cards(GAME, (card,), [])
    hud.peek(GAME, True)
    assert visible == [(hud.labels[1], True), (hud.drawer, True)]
    visible.clear()
    hud.ensure_topmost()
    assert visible == [(hud.labels[1], True), (hud.drawer, True)]
    visible.clear()
    hud.update_cards(GAME, (card,), [])
    assert visible == [(hud.labels[1], True)]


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


def _show_scanned_cards(watcher, pending):
    ids = (1002, 1001, 1048)
    cards = tuple(DetectedHudCard(i, aid, "", 1, watcher.controller.settings.card_title_regions[i])
                  for i, aid in enumerate(ids))
    watcher.tick()
    group, _, done = pending.pop()
    assert group == "ocr"
    done(HudScanResult(True, cards), None)
    return ids


def test_monitor_passes_visible_rects_and_restores_actual_row_on_refocus(monitor, monkeypatch):
    watcher, game, pending = monitor
    rect = WindowRect(0, 0, 1920, 1080)
    game.return_value = (1, rect, True)
    cards = tuple(DetectedHudCard(i, ident, name, 1, (x, .43, .166, .02))
                  for i, (x, ident, name) in enumerate(((.232, None, "心灵净化"),
                                                        (.417, 1328, "暴击律动"), (.602, 1029, "虚幻武器"))))
    scan = Mock(return_value=HudScanResult(True, cards))
    monkeypatch.setattr("hextech_aram.ui.hud_monitor.GameAugmentScanner.scan_frame", scan)
    watcher.tick()
    _, work, done = pending.pop()
    done(work(), None)
    assert watcher.controller.card_slots == (None, 1328, 1029)
    assert watcher.hud.labels[0].name == "心灵净化"
    assert [p.rec.augment_id for p in _three_labels(watcher.hud)[1:]] == [1328, 1029]
    exclusions = watcher.hud.visible_rects()
    assert len(exclusions) == 3
    watcher.tick()
    _, work, done = pending.pop()
    done(work(), None)
    scan.assert_called_with(rect, exclude_rects=exclusions)
    game.return_value = None
    watcher.tick()
    assert not watcher.hud.isVisible()
    game.return_value = (1, rect, True)
    watcher.tick()
    assert watcher.hud.visible_rects() == exclusions


def test_retry_identical_cards_after_native_style_failure(monitor, monkeypatch):
    watcher, _, pending = monitor
    monkeypatch.setattr(game_hud, "_windows_backend", lambda: True)
    monkeypatch.setattr(game_hud, "ensure_topmost", Mock(return_value=True))
    check = Mock(side_effect=[False, True, True, True])
    monkeypatch.setattr(game_hud, "_native_passthrough", check)
    ids = _show_scanned_cards(watcher, pending)
    assert not watcher.hud.labels[0].isVisible() and watcher.controller.card_slots == ids
    watcher.tick()
    assert all(panel.isVisible() for panel in _three_labels(watcher.hud)) and check.call_count == 4


def test_legacy_timer_cannot_interrupt_foreground_scan_and_drawer(monitor, monkeypatch):
    watcher, game, pending = monitor
    c = watcher.controller
    c.settings.auto_ocr = True
    monkeypatch.setattr("hextech_aram.ui.app_controller.QGuiApplication", Mock(focusWindow=lambda: None))
    monkeypatch.setattr("hextech_aram.ui.app_controller.find_lol_game_window", game)
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", lambda key: True)
    captures = []
    c.capturing.connect(captures.append)
    watcher.tick()
    scanner = watcher._scanner
    assert scanner is not None and not c.candidate_ids
    for _ in range(3):
        c._auto_timer.timeout.emit()
        assert watcher._scanner is scanner and watcher.hud.drawer.isVisible()
    assert not captures and not c.ocr_busy and len(pending) == 1


def test_alt_tab_reasserts_visible_panels_and_overlay_twice(monitor, monkeypatch):
    watcher, game, pending = monitor
    c, hud = watcher.controller, watcher.hud
    c.settings.hud_background_mode = "transparent"
    c.settings.auto_ocr = True
    rect = WindowRect(0, 0, 2560, 1440)
    game.return_value = (1, rect, True)
    screen = Mock(geometry=lambda: QRect(0, 0, 2048, 1152), devicePixelRatio=lambda: 1.25)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    monkeypatch.setattr(window_tracker, "is_virtual_key_pressed", lambda key: True)
    overlay = hud.main_window.overlay = OverlayWindow(c)
    overlay.show()
    try:
        ids = _show_scanned_cards(watcher, pending)
        assert all(panel.isVisible() for panel in (*_three_labels(hud), hud.drawer))
        # 只有 40 ms 的抽屉轮询看到失焦，下一次主轮询时已切回。
        game.return_value = (1, rect, False)
        watcher._peek_tick()
        assert not hud.isVisible() and not watcher.topmost_timer.isActive()
        assert overlay.isVisible() and c.card_slots == ids
        panels, mini = Mock(return_value=True), Mock()
        monkeypatch.setattr(game_hud, "ensure_topmost", panels)
        monkeypatch.setattr("hextech_aram.ui.overlay_window.ensure_topmost", mini)
        game.return_value = (1, rect, True)
        watcher.tick()
        visible = [call(panel) for panel in (*_three_labels(hud), hud.drawer)]
        # show 后各自置顶，随后对全部可见窗口重申。
        assert panels.call_args_list == visible * 2
        mini.assert_called_once_with(overlay)
        timer = watcher.topmost_timer
        assert timer.isSingleShot() and timer.isActive() and 250 <= timer.interval() <= 350
        watcher.tick()
        assert mini.call_count == 1 and watcher.peek_timer.isActive()
        assert QSignalSpy(timer.timeout).wait(1200)
        assert not timer.isActive() and panels.call_args_list == visible * 3
        assert mini.call_args_list == [call(overlay)] * 2
        assert len(pending) == 1 and watcher.busy
    finally:
        overlay.close()


@pytest.mark.parametrize("action", ["lost", "new_hwnd", "pause", "preview", "close"])
def test_delayed_topmost_does_not_cross_suspension(monitor, monkeypatch, action):
    watcher, game, pending = monitor
    overlay = watcher.hud.main_window.overlay = Mock(isVisible=lambda: True)
    raise_hud = Mock()
    monkeypatch.setattr(watcher.hud, "ensure_topmost", raise_hud)
    watcher.tick()
    assert watcher.topmost_timer.isActive()
    if action == "lost":
        game.return_value = None
    elif action == "new_hwnd":
        game.return_value = (2, GAME, True)
    elif action == "pause":
        watcher.pause(True)
    elif action == "preview":
        watcher.preview_hud(GAME)
    else:
        watcher.close()
        watcher.controller.phase_changed.emit()
        watcher.tick()
        assert not watcher.timer.isActive()
    watcher.topmost_timer.timeout.emit()
    assert not watcher.topmost_timer.isActive() and not watcher.peek_timer.isActive()
    raise_hud.assert_called_once_with()
    overlay.ensure_topmost.assert_called_once_with()


def test_overlay_alone_tracks_switches_without_scanning(monitor):
    watcher, game, pending = monitor
    c = watcher.controller
    c.settings.peek_hotkey = ""
    c.settings.corner_trigger_enabled = False
    c.set_hud_preference("hud_auto_scan", False)
    overlay = watcher.hud.main_window.overlay = Mock()
    overlay.isVisible.return_value = False
    watcher.tick()
    game.assert_not_called()
    overlay.isVisible.return_value = True
    watcher.tick()
    game.return_value = None
    watcher.tick()
    game.return_value = (1, GAME, True)
    watcher.tick()
    assert watcher.timer.isActive() and not watcher.peek_timer.isActive() and not pending
    assert overlay.ensure_topmost.call_count == 2
    overlay.isVisible.return_value = False
    watcher.topmost_timer.timeout.emit()
    assert overlay.ensure_topmost.call_count == 2


@pytest.mark.parametrize("size", [(160, 28), (1, 1), (319, 720), (1280, 179)])
def test_tiny_client_suspends_until_restored(monitor, size):
    watcher, game, pending = monitor
    ids = _show_scanned_cards(watcher, pending)
    game.return_value = (1, WindowRect(0, 0, *size), True)
    watcher.tick()
    assert not watcher.hud.isVisible() and not watcher.peek_timer.isActive()
    assert not pending and watcher._retry_at == 0 and watcher.controller.card_slots == ids
    game.return_value = (1, GAME, True)
    watcher.tick()
    assert watcher.hud.isVisible() and watcher.peek_timer.isActive() and len(pending) == 1


@pytest.mark.parametrize("changed", [None, (1, GAME, False), (1, WindowRect(0, 0, 160, 28), True)])
def test_capture_failure_during_switch_preserves_cards_without_backoff(monitor, monkeypatch, changed):
    watcher, game, pending = monitor
    ids = _show_scanned_cards(watcher, pending)
    notices = []
    watcher.controller.notice.connect(notices.append)

    def fail_capture(strip):
        game.return_value = changed
        if changed is None:
            raise mss.ScreenShotError("正在最小化")
        raise OSError("切屏中")

    monkeypatch.setattr("hextech_aram.ocr.game_scanner.capture_screen", fail_capture)
    watcher.tick()
    _, work, done = pending.pop()
    result = work()
    assert result is None
    game.return_value = (1, GAME, True)  # 错误交付前已经切回。
    done(result, None)
    assert not watcher.hud.isVisible() and not watcher.busy and not notices
    assert watcher._retry_at == 0 and watcher.controller.card_slots == ids
    watcher.tick()
    assert watcher.hud.isVisible() and watcher.peek_timer.isActive() and len(pending) == 1


def test_real_ocr_error_keeps_backoff_and_resumes_after_preview(monitor, monkeypatch):
    watcher, game, pending = monitor
    clock = Mock(return_value=100.)
    monkeypatch.setattr("hextech_aram.ui.hud_monitor.monotonic", clock)
    _show_scanned_cards(watcher, pending)
    monkeypatch.setattr(watcher._scanner, "scan_frame", Mock(side_effect=RuntimeError("引擎异常")))
    watcher.tick()
    _, work, done = pending.pop()
    with pytest.raises(RuntimeError, match="引擎异常") as caught:
        work()
    game.return_value = None
    watcher.tick()
    done(None, caught.value)
    assert watcher._retry_at == 115 and not watcher._last_cards and not watcher.controller.candidate_ids
    game.return_value = (1, GAME, True)
    watcher.tick()
    assert not pending and watcher.peek_timer.isActive()
    watcher.preview_hud(GAME)
    clock.return_value = 116.
    watcher.stop_preview()
    watcher.tick()
    assert watcher.timer.isActive() and watcher.peek_timer.isActive()
    assert watcher._retry_at == 0 and len(pending) == 1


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
    for position in ("inside_bottom", "above", "inside_top", "below"):
        c.set_hud_preference("hud_label_position", position)
        app.processEvents()
        drawer = watcher.hud.drawer
        assert drawer.isVisible() and drawer.linked and drawer.counters
        for card in _three_labels(watcher.hud):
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
    for panel in _three_labels(watcher.hud):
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
