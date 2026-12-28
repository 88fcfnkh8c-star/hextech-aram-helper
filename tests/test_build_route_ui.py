"""用同一局离线数据验证主窗、浮窗、榜单及点击穿透的 F1 抽屉。"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from hextech_aram.models import LiveMatchState, LivePlayerState
from hextech_aram.monitor import MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.game_hud import GameHud
from hextech_aram.ui.overlay_window import OverlayWindow
from hextech_aram.ui.theme import IconLabel, apply_theme
from hextech_aram.ui.views.live_match_view import LiveMatchView
from hextech_aram.ui.views.tier_list_view import TierListView


def _settle():
    # 浮窗合并同一轮信号，然后等待新控件完成布局。
    for _ in range(4):
        QApplication.processEvents()


@pytest.fixture
def controller(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    c = AppController(offline=True, settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db",
                      icon_dir=tmp_path / "icons", seed=1)
    live = LiveMatchState(LivePlayerState(22, item_ids=(3032, 3085)), elapsed_seconds=200,
                          enemies=(LivePlayerState(36), LivePlayerState(54)), game_id="game-1")
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=live, game_generation=1))
    try:
        yield c
    finally:
        c.shutdown()
        app.processEvents()


@pytest.fixture
def panels(controller):
    view, overlay = LiveMatchView(controller), OverlayWindow(controller)
    hud = GameHud(controller, view)
    try:
        view.resize(316, 640)
        view.show()
        overlay.show()
        _settle()
        yield view, overlay, hud
    finally:
        hud.close()
        overlay.close()
        view.close()


def _pills(surface):
    return [w for w in surface.findChildren(QPushButton, "buildRoute") if w.isVisible()]


def _snapshot_with_builds(c, builds):
    bundle = replace(c.repo.bundle, core_builds={**c.repo.bundle.core_builds, c.hero_id: builds})
    return replace(c.repo.snapshot, bundle=bundle)


@pytest.mark.parametrize("compact", [False, True])
def test_route_clicks_change_both_views_and_visible_f1_drawer(controller, panels, compact):
    c = controller
    view, overlay, hud = panels
    game = WindowRect(0, 0, 1280, 720)
    if compact:
        # 只给紧凑模式留出一条 130 像素高的横带，完整模式即使缩至 75% 仍放不下。
        hud._reserved_boxes = [QRect(0, 130, 1280, 590)]
    hud.peek(game, True)
    drawer = hud.drawer
    changes = QSignalSpy(c.live_changed)
    original = c.live_match

    def check(index):
        _settle()
        advice = c.build_advice
        active = advice.routes[index]
        assert advice.selected_route_index == index and advice.routes[2].is_recommended
        for surface in (view, overlay):
            pills = _pills(surface)
            assert len(pills) == 3 and [p.isChecked() for p in pills] == [i == index for i in range(3)]
            for pill, route in zip(pills, advice.routes, strict=True):
                assert ("★" in pill.text()) == route.is_recommended
                assert route.label in pill.text() and f"{route.win_rate:.1%}" in pill.text()
                assert all(pill.fontMetrics().horizontalAdvance(s) < pill.width() for s in pill.text().splitlines())
                tip = pill.toolTip()
                assert all(c.repo.get_item(i).name in tip for i in route.items)
                assert f"胜率 {route.win_rate:.1%}" in tip and f"登场率 {route.pick_rate:.1%}" in tip
                assert f"场次 {route.games:,}" in tip
            icons = [w.ident for w in surface.findChildren(IconLabel) if w.isVisible() and w.kind == "item"]
            assert tuple(icons[:3]) == active.items
        assert drawer.isVisible() and drawer.compact is compact and drawer.core == active.items
        assert drawer.windowFlags() & Qt.WindowTransparentForInput
        assert f"方案 {index + 1}/3 · {active.label} {active.win_rate:.1%}" in drawer.accessibleName()
        assert f"下一件  {c.repo.get_item(advice.next_item).name}" in drawer.accessibleName()
        assert not drawer.grab().isNull()
        assert c.live_match == original and c.picked_ids == ()

    check(2)
    QTest.mouseClick(_pills(view)[0], Qt.LeftButton)
    check(0)
    assert c.selected_build_index == 0 and c.build_advice.completed_items == ()
    QTest.mouseClick(_pills(overlay)[1], Qt.LeftButton)
    check(1)
    assert c.selected_build_index == 1
    QTest.mouseClick(_pills(view)[1], Qt.LeftButton)
    check(2)
    assert c.selected_build_index is None and changes.count() == 3


def test_tier_list_rows_compare_stats_and_items_without_changing_live_selection(controller):
    c = controller
    c.set_build_route(1)
    view = TierListView(c)
    view.resize(712, 580)
    view.set_wide(True)
    view.show_hero(22)
    view.show()
    _settle()
    try:
        rows = [w for w in view.detail_panel.findChildren(QPushButton, "compareRoute") if w.isVisible()]
        assert len(rows) == 3
        for row, route in zip(rows, c.build_advice.routes, strict=True):
            fields = row.findChildren(QLabel)
            assert all(row.rect().contains(w.geometry()) for w in fields)
            assert all(not a.geometry().intersects(b.geometry())
                       for i, a in enumerate(fields) for b in fields[i + 1:])
            text = " ".join(w.text() for w in fields)
            assert route.label in text and f"胜率 {route.win_rate:.1%}" in text
            assert f"登场率 {route.pick_rate:.1%}" in text and f"{route.games:,} 场" in text
            icons = row.findChildren(IconLabel)
            assert tuple(w.ident for w in icons) == route.items
            QTest.mouseClick(icons[0], Qt.LeftButton)
            assert row.isChecked() and sum(w.isChecked() for w in rows) == 1
            names = " → ".join(c.repo.get_item(i).name for i in route.items)
            assert names in [w.text() for w in view.detail_panel.findChildren(QLabel) if w.isVisible()]
            assert c.selected_build_index == c.build_advice.selected_route_index == 1
    finally:
        view.close()


def test_pinned_route_follows_items_across_sync_and_clears_when_replaced(controller):
    c = controller
    original = c.repo.snapshot
    first, second, last = c.repo.get_core_builds(c.hero_id)
    c.set_build_route(0)

    # 重复行会被引擎过滤，新索引以实际展示的路线为准。
    refreshed = replace(first, games=first.games + 1)
    c._publish_snapshot(_snapshot_with_builds(c, [second, second, refreshed, last]))
    assert c.selected_build_index == c.build_advice.selected_route_index == 1
    assert c.build_advice.core_items == first.items
    assert c.build_advice.routes[1].games == refreshed.games

    # 原位置仍然有效，但装备顺序不同，不能继续固定该位置。
    other = replace(first, items=first.items[::-1])
    c._publish_snapshot(_snapshot_with_builds(c, [second, other, last]))
    assert c.selected_build_index is None
    assert c.build_advice == c.recommender.recommend_live_build(c.live_match)
    c._publish_snapshot(original)
    assert c.selected_build_index is None


@pytest.mark.parametrize("change", ["hero", "generation", "game_id", "timer"])
def test_manual_route_survives_poll_and_disconnect_but_is_scoped_to_match(controller, change):
    c = controller
    c.set_build_route(0)
    live = replace(c.live_match, elapsed_seconds=210)
    snapshot = MatchSnapshot("InProgress", live_match=live, game_generation=1)
    c._apply_snapshot(snapshot)
    c._apply_snapshot(MatchSnapshot("Disconnected", game_generation=1))
    c._apply_snapshot(snapshot)
    assert c.selected_build_index == c.build_advice.selected_route_index == 0
    if change == "hero":
        live = replace(live, player=LivePlayerState(1))
    elif change == "game_id":
        live = replace(live, game_id="game-2")
    elif change == "timer":
        live = replace(live, elapsed_seconds=30)
    c._apply_snapshot(replace(snapshot, game_generation=2 if change == "generation" else 1, live_match=live))
    assert c.selected_build_index is None and c.build_advice == c.recommender.recommend_live_build(live)


def test_unordered_zero_game_route_in_pills_tier_list_and_peek(controller, panels):
    c = controller
    view, overlay, hud = panels
    first, *others = c.repo.get_core_builds(22)
    empty = replace(first, ordered=False, games=0, wins=0, win_rate=0., pick_rate=0.)
    c._publish_snapshot(_snapshot_with_builds(c, [empty, *others]))
    c.set_build_route(0)
    hud.peek(WindowRect(0, 0, 1280, 720), True)
    _settle()
    names = " · ".join(c.repo.get_item(i).name for i in empty.items)
    for surface in (view, overlay):
        pill = _pills(surface)[0]
        assert pill.text().endswith("\n—") and names in pill.toolTip()
        assert "胜率 —" in pill.toolTip() and "登场率 —" in pill.toolTip()
    assert "%" not in hud.drawer.route_text
    assert f"核心  {names}" in hud.drawer.accessibleName()

    tier = TierListView(c)
    try:
        tier.set_wide(True)
        tier.show_hero(22)
        tier.show()
        _settle()
        row = next(w for w in tier.detail_panel.findChildren(QPushButton, "compareRoute") if w.isVisible())
        row.click()
        assert names in row.toolTip()
        stats = " ".join(w.text() for w in row.findChildren(QLabel))
        assert "胜率 —" in stats and "登场率 —" in stats
        assert names in [w.text() for w in tier.detail_panel.findChildren(QLabel) if w.isVisible()]
    finally:
        tier.close()


def test_single_route_has_no_switcher_and_missing_stats_are_not_zero_percent(controller, panels, monkeypatch):
    c = controller
    view, overlay, hud = panels
    c.set_build_route(2)
    monkeypatch.setitem(c.repo.bundle.core_builds, 22, [])
    c._refresh_live()
    assert c.selected_build_index is None and len(c.build_advice.routes) == 1
    _settle()
    assert not _pills(view) and not _pills(overlay)
    hud.peek(WindowRect(0, 0, 1280, 720), True)
    assert hud.drawer.route_text == "方案 1/1 · 常用装备"


def test_conflicting_route_never_claims_all_items_are_complete(controller, panels):
    c = controller
    view, overlay, hud = panels
    live = LiveMatchState(LivePlayerState(901, item_ids=(3033, 3508, 3031)))
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=live, game_generation=2))
    c.settings.hud_background_mode = "transparent"
    hud.peek(WindowRect(0, 0, 1280, 720), True)
    _settle()
    QTest.mouseClick(_pills(overlay)[1], Qt.LeftButton)
    _settle()
    assert c.build_advice.next_item is None and c.build_advice.blocked_items == (3036,)
    for surface in (view, overlay):
        assert any("互斥" in label.text() for label in surface.findChildren(QLabel) if label.isVisible())
    assert "互斥" in hud.drawer.accessibleName() and "核心装备已完成" not in hud.drawer.accessibleName()
    assert not hud.drawer.grab().isNull()


def test_preview_routes_are_selectable_before_demo_match_and_reset_on_start(controller):
    c = controller
    c.set_demo(True)
    c.set_hero(22)
    c.demo_draw()
    view = LiveMatchView(c)
    try:
        view.show()
        _settle()
        QTest.mouseClick(_pills(view)[1], Qt.LeftButton)
        _settle()
        assert c.live_match is None and c.selected_build_index == 1 and _pills(view)[1].isChecked()
        first, second, last = c.repo.get_core_builds(c.hero_id)
        c._publish_snapshot(_snapshot_with_builds(c, [second, first, last]))
        _settle()
        assert c.build_advice is None and c.selected_build_index == 0 and _pills(view)[0].isChecked()
        c.demo_live()
        assert c.selected_build_index is None and c.build_advice == c.recommender.recommend_live_build(c.live_match)
    finally:
        view.close()
