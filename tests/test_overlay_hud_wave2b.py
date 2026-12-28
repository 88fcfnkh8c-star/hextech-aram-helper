"""以离屏 Qt 窗口验证浮窗、扫描排除框和出装抽屉使用相同的物理坐标。"""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from hextech_aram.models import BuildAdvice, DetectedHudCard, LiveMatchState, LivePlayerState
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ocr.augment_matcher import AugmentMatch
from hextech_aram.ui import game_hud
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.augment_copy import MYSTERY_NOTE
from hextech_aram.ui.overlay_window import OverlayWindow
from hextech_aram.ui.theme import apply_theme


def _settle():
    # 浮窗采用 0ms 合并刷新，插入卡片后 Qt 还会投递布局和滚动范围事件。
    for _ in range(4):
        QApplication.processEvents()


@pytest.fixture
def hud(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    c = AppController(offline=True, settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db",
                      icon_dir=tmp_path / "icons", seed=3)
    window = QWidget()
    window.overlay = OverlayWindow(c)
    panels = game_hud.GameHud(c, window)
    try:
        yield panels
    finally:
        panels.close()
        window.overlay.close()
        window.close()
        c.shutdown()
        app.processEvents()


@pytest.mark.parametrize("status", [{"identity_unconfirmed": True}, {"is_loading": True}])
@pytest.mark.parametrize("untracked", [False, True])
def test_overlay_shows_status_while_manual_candidates_are_paused(hud, status, untracked):
    c, overlay = hud.controller, hud.main_window.overlay
    ready = MatchSnapshot("InProgress", live_match=LiveMatchState(LivePlayerState(22)))
    c._apply_snapshot(ready)
    slot = AugmentMatch(None, 1., True, "心灵净化") if untracked else AugmentMatch(c.repo.get_augment(1002), 1.)
    c.set_candidate_matches([slot], origin="manual")
    overlay.show()
    _settle()
    assert overlay.heading.text() == "海克斯小军师"

    c._apply_snapshot(MatchSnapshot("InProgress", **status))
    _settle()
    assert c.has_offer and not overlay.confirm_buttons
    labels = {w.text() for w in overlay.body.findChildren(QLabel) if w.isVisible()}
    assert c.connection_text in labels and slot.name not in labels

    c._apply_snapshot(ready)
    _settle()
    assert slot.name in {w.text() for w in overlay.body.findChildren(QLabel) if w.isVisible()}


def test_overlay_keeps_status_when_manual_offer_has_no_recommendation(hud, monkeypatch):
    c, overlay = hud.controller, hud.main_window.overlay
    monkeypatch.setattr(c.recommender, "recommend_augments", lambda *args, **kwargs: [])
    c.set_candidates((1002,))
    overlay.show()
    _settle()
    assert c.has_offer and not overlay.confirm_buttons
    assert c.connection_text in {w.text() for w in overlay.body.findChildren(QLabel) if w.isVisible()}


@pytest.mark.parametrize("count", [1, 2, 3])
def test_untracked_cards_keep_overlay_in_offer_mode_with_no_fake_confirmation(hud, count):
    c, overlay = hud.controller, hud.main_window.overlay
    c.set_demo(True)
    c.demo_live()
    assert c.live_match and c.build_advice
    overlay.show()
    slots = [AugmentMatch(c.repo.get_augment(aid), 1.) for aid in (1001, 1002, 1048)]
    for i, name in enumerate(("心灵净化", "补充卡二", "补充卡三")[:count]):
        slots[i] = AugmentMatch(None, 1., True, name)
    c.set_candidate_matches(slots, origin="f8")
    _settle()
    assert "海克斯小军师" in overlay.heading.text()
    assert len(overlay.confirm_buttons) == 3 - count
    labels = {w.text(): w for w in overlay.body.findChildren(QLabel) if w.isVisible()}
    for side, slot in zip("左中右", slots):
        panel = labels[slot.name].parentWidget()
        if slot.known_untracked:
            assert not panel.findChildren(QPushButton)
            assert {"神秘卡", MYSTERY_NOTE} <= {w.text() for w in panel.findChildren(QLabel)}
            assert panel.findChild(QLabel, "actionIcon").property("kind") == "mystery"
            assert labels[slot.name].x() - labels[side].geometry().right() - 1 == 5
    # 三个 ID 均为空时，名称变化也应触发浮窗刷新。
    slots[0] = AugmentMatch(None, 1., True, "新补充卡")
    c.set_candidate_matches(slots, origin="hud")
    _settle()
    assert "新补充卡" in {w.text() for w in overlay.body.findChildren(QLabel) if w.isVisible()}


def _screen(dpr):
    logical = QRect(-1280, 40, round(1280 / dpr), round(720 / dpr))
    return SimpleNamespace(geometry=lambda: logical, availableGeometry=lambda: logical, devicePixelRatio=lambda: dpr)


def test_overlay_only_scrolls_while_avoiding_cards_at_reduced_height(hud, monkeypatch):
    c, overlay = hud.controller, hud.main_window.overlay
    overlay.show()
    slots = [AugmentMatch(None, 1., True, name) for name in ("心灵净化", "补充卡二", "补充卡三")]
    c.set_candidate_matches(slots, origin="f8")
    c.ocr_finished.emit(slots)
    scroll, body = overlay._scroll, overlay.body
    bar = scroll.verticalScrollBar()

    def check_uncompressed():
        _settle()
        assert scroll.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert not bar.isVisible() and not bar.maximum()
        assert scroll.height() == overlay._body_height == max(
            body.heightForWidth(scroll.width()), body.sizeHint().height(), body.minimumSizeHint().height())
        badges = [w for w in body.findChildren(QLabel) if w.text() == "神秘卡" and w.isVisible()]
        assert len(badges) == 3
        for label in (overlay.percent, *badges):
            assert label.width() >= label.sizeHint().width()
            assert label.visibleRegion().boundingRect() == label.rect()

    check_uncompressed()
    game = WindowRect(-1280, 40, 1280, 720)
    monkeypatch.setattr(overlay, "screen", lambda: _screen(1.75))
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (8, game, True))
    overlay.avoid_cards(game, ())
    _settle()
    assert scroll.height() < overlay._body_height
    assert scroll.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
    assert bar.isVisible() and 0 < bar.width() <= 6
    bar.setValue(bar.maximum())
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    overlay._avoid_game()
    check_uncompressed()


@pytest.mark.parametrize("dpr,custom", [(1.25, False), (1.5, True), (1.75, False)])
def test_default_overlay_avoids_calibrated_and_detected_titles_until_dragged(hud, monkeypatch, dpr, custom):
    c, overlay = hud.controller, hud.main_window.overlay
    screen = _screen(dpr)
    game = WindowRect(-1280, 40, 1280, 720)
    monkeypatch.setattr(overlay, "screen", lambda: screen)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (8, game, True))
    c.settings.hud_overlay_enabled = False
    if custom:
        c.settings.card_title_regions[2] = (.64, .35, .18, .10)
    physical = QRect(-1280, 40, 1280, 720)
    titles = [game_hud._title_rect(physical, region) for region in c.settings.card_title_regions]
    if not custom:
        # 第一帧还不知道实测行高，浮窗也不能盖住默认宽带探测可能命中的偏移标题。
        titles.extend(game_hud._title_rect(physical, (x, .31, w, .19))
                      for x, _, w, _ in c.settings.card_title_regions)

    def check_exclusion():
        _settle()
        exclusion, = hud.visible_rects()
        box = QRect(exclusion.left, exclusion.top, exclusion.width, exclusion.height)
        assert physical.contains(box)
        assert all(not box.intersects(title) for title in titles)
        return box

    overlay.move(screen.geometry().right() - overlay.width() - 20, screen.geometry().top() + 60)
    c.set_candidates((1001, 1002, 1048))
    overlay.show()
    first = check_exclusion()
    assert overlay._scroll.verticalScrollBar().maximum() > 0 and not overlay.collapsed
    # 实测字框和当前校准框不在同一行，即使关闭贴片也不能让浮窗盖住该行。
    ratio = ((first.center().x() - game.left) / game.width, (first.top() + 10 - game.top) / game.height, .1, .05)
    titles.append(game_hud._title_rect(physical, ratio))
    assert first.intersects(titles[-1])
    hud.update_cards(game, (DetectedHudCard(2, 1048, "", 1., ratio),), c.recommendations)
    check_exclusion()
    overlay.toggle_collapsed()
    c.set_candidates(())
    c.ocr_error.emit("识图卡住啦，试试手动快搜~")
    check_exclusion()
    assert overlay.ocr_feedback.isVisible() and not overlay.confirm_buttons
    assert not overlay.ocr_feedback.visibleRegion().isEmpty()
    c.set_candidates((1001, 1002, 1048))
    check_exclusion()
    QTest.mousePress(overlay.bar, Qt.LeftButton, pos=QPoint(5, 5))
    QTest.mouseMove(overlay.bar, QPoint(12, 15))
    QTest.mouseRelease(overlay.bar, Qt.LeftButton, pos=QPoint(12, 15))
    assert overlay._dragged
    overlay.move(screen.geometry().right() - overlay.width() - 20, screen.geometry().top() + 60)
    start = overlay.pos()
    c.set_candidates((1001, 1048))
    _settle()
    hud.avoid_overlay(game)
    assert overlay.pos() == start


@pytest.mark.parametrize("dpr,corner", [(1.5, "top_left"), (1.75, "top_right")])
def test_720p_high_dpi_peek_keeps_core_build_visible_between_titles_and_tags(hud, monkeypatch, dpr, corner):
    c, drawer = hud.controller, hud.drawer
    screen = _screen(dpr)
    monkeypatch.setattr(game_hud, "QGuiApplication",
                        SimpleNamespace(screens=lambda: [screen], platformName=lambda: "offscreen"))
    game = WindowRect(-1280, 40, 1280, 720)
    physical = QRect(-1280, 40, 1280, 720)
    overlay = hud.main_window.overlay
    monkeypatch.setattr(overlay, "screen", lambda: screen)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (8, game, True))
    c.set_candidates((1001, 1002, 1048))
    overlay.show()
    _settle()
    c.settings.hud_label_position = "below"
    c.settings.corner_position = corner
    c.build_advice = BuildAdvice(1, (1001, 3006, 3031), optional_items=(3089,), next_item=3031)
    c.picked_ids = (3081,)
    monkeypatch.setattr(c.repo, "get_augment_items", lambda *_: [SimpleNamespace(item_id=3020)])
    for y, height in ((.355, .085), (.265, .21)):
        regions = [(x, y, w, height) for x, _, w, _ in c.settings.card_title_regions]
        c.settings.card_title_regions = regions
        cards = tuple(DetectedHudCard(i, None, "", 0, r) for i, r in enumerate(regions))
        hud.update_cards(game, cards, [])
        _settle()
        hud.peek(game, True)
        assert all(tag.isVisible() for tag in hud.labels[:3]) and not hud.labels[3].isVisible()
        assert drawer.isVisible() and drawer.compact
        assert "下一件" in drawer.accessibleName() and "备选" not in drawer.accessibleName()
        assert not drawer.grab().isNull()
        box = game_hud._physical_box(drawer.frameGeometry(), screen)
        assert physical.contains(box) and box.width() >= 308
        assert all(not box.intersects(r) for r in hud._reserved_boxes)
        assert not box.intersects(game_hud._physical_box(overlay.frameGeometry(), screen))
        if dpr == 1.75 and y == .265:
            assert .8 < drawer.width() / 308 < .9
    # 放大窗口后，未变化的数据也应恢复完整抽屉。
    hud.peek(WindowRect(0, 0, 1920, 1080), True)
    assert not drawer.compact and drawer.isVisible()
    assert "备选" in drawer.accessibleName() and "联动" in drawer.accessibleName()
