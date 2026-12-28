"""用 Qt 真实鼠标键盘事件校验选区，只模拟系统热键注册，不占用桌面快捷键。"""

import ctypes
import os
from dataclasses import replace
from threading import current_thread, main_thread
from time import monotonic
from ctypes import wintypes
from threading import Event, Thread
from unittest.mock import Mock, call

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QByteArray, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from hextech_aram.config import AppSettings, DEFAULT_OCR_REGIONS
from hextech_aram.data.repository import DataRepository
from hextech_aram.models import LiveMatchState, LivePlayerState
from hextech_aram.monitor import MatchSnapshot
from hextech_aram.monitor import window_tracker
from hextech_aram.storage import MatchStore
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ui import theme
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.hotkeys import GlobalHotkeys, parse_hotkey
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.region_calibrator import RegionCalibrator
from hextech_aram.ui.views.settings_view import SettingsView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_windows_dark_titlebar_parameters_and_fallback(app, monkeypatch):
    widget = Mock()
    widget.winId.return_value = 123
    theme.apply_windows_dark_titlebar(widget)
    widget.winId.assert_not_called()
    platform = Mock()
    platform.platformName.return_value = "windows"
    monkeypatch.setattr(theme, "QApplication", platform)
    monkeypatch.setattr(theme, "sys", Mock(platform="win32"))
    dwm = Mock()
    monkeypatch.setattr(ctypes, "windll", Mock(dwmapi=dwm), raising=False)
    theme.apply_windows_dark_titlebar(widget)
    attrs = [(hwnd.value, attr, ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))[0], size)
             for hwnd, attr, ptr, size in (c.args for c in dwm.DwmSetWindowAttribute.call_args_list)]
    assert attrs == [(123, 20, 1, 4), (123, 35, 0x211107, 4), (123, 34, 0x21333D, 4)]
    dwm.DwmSetWindowAttribute.side_effect = OSError("旧系统不支持")
    theme.apply_windows_dark_titlebar(widget)


def test_hotkey_syntax():
    assert parse_hotkey("F8") == (0, 0x77)
    assert parse_hotkey("f9") == (0, 0x78)
    assert parse_hotkey("Alt+Q") == (1, ord("Q"))
    assert parse_hotkey(" Ctrl + SHIFT + x ") == (6, ord("X"))
    assert parse_hotkey("Win+2") == (8, ord("2"))
    assert parse_hotkey("Control+PageDown") == (2, 0x22)
    for text in ("", "F25", "Ctrl+", "Ctrl+Control+A", "Alt++Q", "Shift+汉", "Meta+X"):
        with pytest.raises(ValueError, match="快捷键"):
            parse_hotkey(text)


@pytest.fixture
def hotkeys(app, monkeypatch):
    manager = GlobalHotkeys(Mock(), Mock())
    manager._api = Mock()
    manager._api.RegisterHotKey.return_value = True
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1409, raising=False)
    try:
        yield manager
    finally:
        manager.close()


def _dispatch(manager, ident, kind=b"windows_generic_MSG", message=0x0312):
    msg = wintypes.MSG(message=message, wParam=ident)
    return manager.nativeEventFilter(QByteArray(kind), ctypes.addressof(msg))


def test_native_hotkey_dispatch_swap_and_close(hotkeys):
    api = hotkeys._api
    ocr, overlay = hotkeys.actions
    assert hotkeys.reload("F8", "Alt+Q") == ""
    first, second = (c.args[1] for c in api.RegisterHotKey.call_args_list)
    assert first != second
    assert api.RegisterHotKey.call_args_list == [
        call(None, first, 0x4000, 0x77), call(None, second, 0x4001, ord("Q")),
    ]
    assert _dispatch(hotkeys, first, message=0x0100) == (False, 0)
    assert _dispatch(hotkeys, first, b"other") == (False, 0)
    assert _dispatch(hotkeys, 0) == (False, 0)
    assert _dispatch(hotkeys, first) == (True, 0)
    assert _dispatch(hotkeys, second, b"windows_dispatcher_MSG") == (True, 0)
    ocr.assert_called_once_with()
    overlay.assert_called_once_with()

    assert hotkeys.reload("Alt+Q", "F8") == ""
    assert api.RegisterHotKey.call_count == 2
    assert _dispatch(hotkeys, first) == (True, 0)
    assert overlay.call_count == 2
    hotkeys.close()
    hotkeys.close()
    assert api.UnregisterHotKey.call_count == 2
    api.UnregisterHotKey.assert_has_calls([call(None, first), call(None, second)], any_order=True)
    assert _dispatch(hotkeys, first) == (False, 0)


def test_hotkey_reload_failure_rolls_back_only_new_keys(hotkeys):
    api = hotkeys._api
    assert "相同" in hotkeys.reload("Alt+q", "ALT + Q")
    assert "无效" in hotkeys.reload("F8", "F30")
    api.RegisterHotKey.assert_not_called()
    assert hotkeys.reload("F8", "F9") == ""
    first, second = (c.args[1] for c in api.RegisterHotKey.call_args_list)
    api.RegisterHotKey.side_effect = (True, False)
    error = hotkeys.reload("Ctrl+Shift+X", "F10")
    assert "F10" in error and "1409" in error
    pending = api.RegisterHotKey.call_args_list[-2].args[1]
    assert pending not in (first, second)
    api.UnregisterHotKey.assert_called_once_with(None, pending)
    assert _dispatch(hotkeys, pending) == (False, 0)
    assert _dispatch(hotkeys, first) == (True, 0)
    assert _dispatch(hotkeys, second) == (True, 0)
    for callback in hotkeys.actions:
        callback.assert_called_once_with()


def test_initial_registration_can_retry_then_replace_one_key(hotkeys):
    api = hotkeys._api
    api.RegisterHotKey.side_effect = (True, False)
    assert "F9" in hotkeys.reload("F8", "F9")
    first = api.RegisterHotKey.call_args_list[0].args[1]
    api.UnregisterHotKey.assert_called_once_with(None, first)
    assert _dispatch(hotkeys, first) == (False, 0)

    api.RegisterHotKey.side_effect = None
    api.reset_mock()
    assert hotkeys.reload("F8", "F9") == ""
    old, retained = (c.args[1] for c in api.RegisterHotKey.call_args_list)
    assert hotkeys.reload("Ctrl+Shift+X", "F9") == ""
    new = api.RegisterHotKey.call_args.args[1]
    assert api.RegisterHotKey.call_count == 3
    api.UnregisterHotKey.assert_called_once_with(None, old)
    assert _dispatch(hotkeys, old) == (False, 0)
    assert _dispatch(hotkeys, new) == (True, 0)
    assert _dispatch(hotkeys, retained) == (True, 0)


@pytest.fixture
def controller(app, tmp_path):
    c = AppController(DataRepository(tmp_path / "cache", offline=True),
                      settings_path=tmp_path / "settings.json", db_path=tmp_path / "个人战绩.db",
                      icon_dir=tmp_path / "图标")
    try:
        yield c
    finally:
        c.shutdown()


def test_live_top_augments_follow_rankings_and_yield_to_choices(controller, app, monkeypatch):
    theme.apply_theme(app)
    c = controller
    c.set_demo(True)
    c.set_hero(1)
    c.demo_live()
    window = MainWindow(c, register_hotkeys=False)
    panel = window.match_view.live_view.top_augments

    def check_rows():
        app.processEvents()
        assert panel.isVisible()
        icons = [icon for icon in panel.findChildren(theme.IconLabel) if icon.isVisible()]
        labels = [widget for widget in panel.findChildren(QLabel) if widget.isVisible()]
        texts = {widget.text() for widget in labels}
        assert {"本英雄优选海克斯 Top 4", "平滑胜率"} <= texts
        stats = c.repo.get_normal_hero_augments(c.hero_id)
        expected = c.recommender.recommend_augments(
            c.hero_id, [s.augment_id for s in stats if s.games], c.picked_ids, strategy=c.settings.strategy,
        )[:4]
        assert len(icons) == 4
        for icon, rec in zip(icons, expected):
            meta = c.repo.get_augment(rec.augment_id)
            assert (icon.kind, icon.ident) == ("augment", rec.augment_id)
            assert {meta.name, f"{rec.smoothed_win_rate:.1%}"} <= texts
            assert any("●" in label.text() and theme.RARITY_NAMES[meta.rarity] in label.text()
                       and theme.RARITY_COLORS[meta.rarity] in label.styleSheet() for label in labels)
        return icons

    try:
        window.show()
        icons = check_rows()
        area = window.match_view.currentWidget()
        assert area.horizontalScrollBar().maximum() == area.verticalScrollBar().maximum() == 0
        c.live_changed.emit()
        assert check_rows() == icons
        c.set_candidates([icon.ident for icon in icons[:3]])
        assert not panel.isVisible()
        c.confirm_pick(icons[0].ident)
        assert not c.candidate_ids and c.picked_ids
        assert all(icon.ident not in c.picked_ids for icon in check_rows())
        c.set_band("high")
        check_rows()
        c.set_hud_preference("strategy", "highroll")
        check_rows()
        monkeypatch.setitem(c.repo.bundle.bands["casual"].hero_augments, c.hero_id, [])
        c.set_band("casual")
        assert not panel.isVisible()
        c.set_band("all")
        check_rows()
        c.demo_end()
        assert not panel.isVisible()
    finally:
        window.quit_application()


def test_three_hotkeys_dispatch_persist_swap_and_rollback(controller, monkeypatch):
    c = controller
    c.set_demo(True)
    manager = c.hotkeys
    api = manager._api = Mock()
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1409, raising=False)
    hide = Mock()
    c.hide_all_requested.connect(hide)
    c.start()
    first, second, third = (entry.args[1] for entry in api.RegisterHotKey.call_args_list)
    assert api.RegisterHotKey.call_args == call(None, third, 0x4000, 0x79)
    assert _dispatch(manager, third) == (True, 0)
    hide.assert_called_once_with()
    assert c.set_hotkeys("F10", "F8", "F9") == ""
    assert api.RegisterHotKey.call_count == 3 and not api.UnregisterHotKey.called
    assert _dispatch(manager, second) == (True, 0) and hide.call_count == 2

    api.RegisterHotKey.side_effect = (True, True, False)
    error = c.set_hotkeys("Alt+Q", "Ctrl+Shift+A", "Ctrl+H")
    assert "Ctrl+H" in error and "1409" in error
    new = [entry.args[1] for entry in api.RegisterHotKey.call_args_list[-3:]]
    assert len(set(new) | {first, second, third}) == 6
    api.UnregisterHotKey.assert_has_calls([call(None, new[0]), call(None, new[1])], any_order=True)
    assert _dispatch(manager, second) == (True, 0) and hide.call_count == 3
    assert c.demo and AppSettings.load(c.settings_path) == c.settings == AppSettings(
        demo_mode=False, ocr_hotkey="F10", overlay_hotkey="F8", hide_hotkey="F9", close_to_tray=False)

    api.RegisterHotKey.side_effect = None
    assert c.set_hotkeys("Alt+Q", "Ctrl+Shift+A", "Ctrl+H") == ""
    assert AppSettings.load(c.settings_path) == c.settings
    assert _dispatch(manager, second) == (False, 0)
    c.shutdown()
    assert api.UnregisterHotKey.call_count == 8
    assert _dispatch(manager, new[2]) == (False, 0)


def test_visibility_settings_and_three_way_conflict_validation(controller):
    c = controller
    c.set_demo(True)
    c.start(register_hotkeys=False)
    assert c.set_hotkeys("F8", "F9", "Alt+H") == ""
    for ocr, overlay, hide in [
        ("Ctrl+Shift+X", "shift + control + x", "F10"),
        ("Ctrl+X", "F9", "control+x"),
        ("F8", "Alt+Q", "ALT + q"),
    ]:
        assert "相同" in c.set_hotkeys(ocr, overlay, hide)
    assert "无效" in c.set_hotkeys("F8", "F9", "F30")
    assert c.settings.hide_hotkey == "Alt+H"
    c.set_visibility_preference("hide_main_on_game_start", False)
    c.set_visibility_preference("show_overlay_on_game_start", True)
    c.set_visibility_preference("restore_main_on_game_end", False)
    c.set_visibility_preference("close_to_tray", False)
    assert AppSettings.load(c.settings_path) == AppSettings(
        demo_mode=False, hide_hotkey="Alt+H", hide_main_on_game_start=False,
        show_overlay_on_game_start=True, restore_main_on_game_end=False, close_to_tray=False, close_action="exit")


def test_close_action_combo_and_legacy_switch_stay_in_sync(controller):
    c = controller
    view = SettingsView(c)
    try:
        combo = view.close_action_combo
        assert combo.currentData() == "ask" and c.settings.close_to_tray
        assert [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())] == [
            ("ask", "每次关闭时询问"), ("tray", "最小化到系统托盘"), ("exit", "直接退出程序")]
        # 即使布尔值未变化，旧接口也代表玩家明确指定了动作。
        c.set_visibility_preference("close_to_tray", True)
        assert combo.currentData() == "tray"
        for action in ("exit", "tray", "ask"):
            combo.setCurrentIndex(combo.findData(action))
            saved = AppSettings.load(c.settings_path)
            assert saved == c.settings and saved.close_action == action
            assert saved.close_to_tray is (action == "tray")
        c.set_visibility_preference("close_to_tray", False)
        assert combo.currentData() == "exit"
        with pytest.raises(ValueError):
            c.set_close_action("invalid")
        assert AppSettings.load(c.settings_path).close_action == c.settings.close_action == "exit"
    finally:
        view.close()


def test_hud_controls_and_independent_legacy_ocr(controller):
    c = controller
    view = SettingsView(c)
    reranked = Mock()
    c.strategy_changed.connect(reranked)
    try:
        assert view.strategy.currentText() == "稳健上分"
        position = view.hud_label_position
        assert position.currentData() == "inside_bottom"
        assert [(position.itemData(i), position.itemText(i)) for i in range(position.count())] == [
            ("inside_bottom", "卡内空白处（推荐）"), ("above", "卡片上方"),
            ("below", "卡片下方"), ("inside_top", "卡内顶部")]
        assert view.hud_auto_scan.isChecked() and not view.auto_ocr.isChecked()
        assert "关闭「后台自动扫卡」时生效" in view.auto_ocr.toolTip()
        for combo, value in ((view.strategy, "highroll"), (view.hud_label_position, "inside_top"),
                             (view.hud_background_mode, "solid"), (view.corner_position, "top_left")):
            combo.setCurrentIndex(combo.findData(value))
        reranked.assert_called_once()
        view.auto_ocr.click()
        assert view.hud_auto_scan.isChecked()
        for check in (view.hud_auto_scan, view.hud_overlay_enabled, view.corner_trigger_enabled, view.dock_to_client):
            check.click()
        assert not view.hud_label_position.isEnabled() and not view.corner_position.isEnabled()
        assert AppSettings.load(c.settings_path) == AppSettings(
            strategy="highroll", hud_auto_scan=False, hud_overlay_enabled=False,
            hud_label_position="inside_top", hud_background_mode="solid",
            corner_trigger_enabled=False, corner_position="top_left", dock_to_client=False, auto_ocr=True,
            close_to_tray=False)
    finally:
        view.close()


def test_peek_hotkey_conflict_and_global_key_takeover(controller):
    c = controller
    c.set_demo(True)
    c.start(register_hotkeys=False)
    view = SettingsView(c)
    try:
        key = view.peek_hotkey
        assert [key.itemData(i) for i in range(key.count())] == [""] + [f"F{i}" for i in range(1, 12)]
        key.setCurrentIndex(key.findData("F8"))
        assert "F8" in view.hud_hint.text()
        assert key.currentData() == c.settings.peek_hotkey == "F1"
        key.setCurrentIndex(key.findData(""))
        assert not AppSettings.load(c.settings_path).peek_hotkey
        key.setCurrentIndex(key.findData("F11"))
        assert "F8" not in view.hud_hint.text() and AppSettings.load(c.settings_path).peek_hotkey == "F11"
        view.ocr_hotkey.setText("Ctrl+F11")
        QTest.keyClick(view.ocr_hotkey, Qt.Key_Return)
        assert key.currentData() == "" and "全局热键" in view.hud_hint.text()
        saved = AppSettings.load(c.settings_path)
        assert saved.ocr_hotkey == "Ctrl+F11" and not saved.peek_hotkey
    finally:
        view.close()


def test_retry_unchanged_hotkeys_after_startup_conflict(controller, monkeypatch):
    c = controller
    c.set_demo(True)
    api = c.hotkeys._api = Mock()
    api.RegisterHotKey.side_effect = (True, True, False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1409, raising=False)
    view = SettingsView(c)
    try:
        c.start()
        assert "F10" in view.hotkey_hint.text() and "回车重试" in view.hotkey_hint.text()
        assert api.UnregisterHotKey.call_count == 2
        c.set_opacity(.8)
        assert "1409" in view.hotkey_hint.text()
        api.RegisterHotKey.side_effect = None
        api.RegisterHotKey.return_value = True
        QTest.keyClick(view.hide_hotkey, Qt.Key_Return)
        assert api.RegisterHotKey.call_count == 6
        assert not c.hotkey_error and "1409" not in view.hotkey_hint.text()
        hide = Mock()
        c.hide_all_requested.connect(hide)
        assert _dispatch(c.hotkeys, api.RegisterHotKey.call_args.args[1]) == (True, 0)
        hide.assert_called_once_with()
    finally:
        view.close()


@pytest.mark.parametrize("finish", ["EndOfGame", "ChampSelect", "Lobby"])
def test_game_visibility_once_per_real_match(controller, finish):
    c = controller
    visibility, overlays = [], []
    c.game_visibility_changed.connect(visibility.append)
    c.show_overlay_requested.connect(lambda: overlays.append(c.phase))
    c.settings.show_overlay_on_game_start = True
    for phase in ("ChampSelect", "GameStart", "InProgress", "InProgress", "Disconnected", "InProgress"):
        c._apply_snapshot(MatchSnapshot(phase))
    assert c.in_game and visibility == [True] and overlays == ["GameStart"]
    for phase in (finish, "ChampSelect"):
        c._apply_snapshot(MatchSnapshot(phase))
    assert not c.in_game and visibility == [True, False]
    c.settings.restore_main_on_game_end = False
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c._apply_snapshot(MatchSnapshot(finish))
    assert visibility == [True, False, True]
    c.settings.hide_main_on_game_start = False
    c.settings.restore_main_on_game_end = True
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c._apply_snapshot(MatchSnapshot(finish))
    assert visibility == [True, False, True] and len(overlays) == 3
    c.set_demo(True)
    c.demo_live()
    c.demo_end()
    c.set_demo(False)
    c._apply_snapshot(MatchSnapshot("ChampSelect"))
    assert not c.in_game and visibility == [True, False, True] and len(overlays) == 3


@pytest.mark.parametrize("finish", ["EndOfGame", "ChampSelect", "Lobby"])
def test_game_end_keeps_previously_hidden_main_window_hidden(controller, finish):
    c = controller
    changes = []
    c.game_visibility_changed.connect(changes.append)
    c.main_window_hidden = True
    for phase in ("ChampSelect", "GameStart", "InProgress", finish):
        c._apply_snapshot(MatchSnapshot(phase))
    assert changes == [True] and not c.in_game
    c.main_window_hidden = False
    for phase in ("InProgress", finish):
        c._apply_snapshot(MatchSnapshot(phase))
    assert changes == [True, True, False]


@pytest.mark.parametrize("already_hidden", [True, False])
def test_aborted_load_restores_only_auto_hidden_window_after_sustained_disconnect(controller, already_hidden):
    c = controller
    changes = []
    c.game_visibility_changed.connect(changes.append)
    c.main_window_hidden = already_hidden
    c._apply_snapshot(MatchSnapshot("InProgress", is_loading=True))
    c._apply_snapshot(MatchSnapshot("Disconnected"))
    assert changes == [True] and c.in_game
    c._apply_snapshot(MatchSnapshot("Disconnected"))
    c._apply_snapshot(MatchSnapshot("Disconnected"))
    assert changes == ([True] if already_hidden else [True, False])
    assert not c.in_game and not c._auto_hidden


def test_unconfirmed_identity_stops_recommendations_and_recovers_in_same_phase(controller, monkeypatch):
    c = controller
    live = LiveMatchState(LivePlayerState(22))
    ready = MatchSnapshot("InProgress", live_match=live)
    c._apply_snapshot(ready)
    c.set_candidates([1002], automatic=True)
    assert c.recommendations and c.build_advice
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=live, live_stale=True))
    assert c.build_advice and c.recommendations and "沿用" in c.connection_text
    c._apply_snapshot(MatchSnapshot("InProgress", game_mode="ARAM", identity_unconfirmed=True))
    assert not c.recommendations and not c.candidate_ids and not c.build_advice and not c.live_match
    assert "身份未确认" in c.connection_text and not c.is_loading
    with monkeypatch.context() as m:
        m.setattr(c.recommender, "recommend_augments", Mock(side_effect=AssertionError("身份未确认")))
        c.set_candidates([1002])
        assert not c.recommendations
    c._apply_snapshot(ready)
    assert c.recommendations and c.build_advice and not c.identity_unconfirmed


def _settle_match(c, monkeypatch):
    flow = c.orchestrator
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: "EndOfGame")
    monkeypatch.setattr(flow.lcu, "get_eog_stats", lambda: {
        "gameId": 771, "won": True, "championId": 22, "augmentIds": [1002],
    })
    c._apply_snapshot(flow.poll_once())
    assert c.last_record == c.store.get_match("771")
    return flow


def test_disconnected_manual_pick_remove_clear_never_touch_last_result(controller, monkeypatch):
    c = controller
    flow = _settle_match(c, monkeypatch)
    saved = c.last_record
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: None)
    monkeypatch.setattr(flow.live, "poll_once", lambda: None)
    c._apply_snapshot(flow.poll_once())
    assert c.phase == "Disconnected" and not c.last_record
    replace = Mock(wraps=flow.try_replace_augments)
    monkeypatch.setattr(flow, "try_replace_augments", replace)
    for aid in (1002, 1048):
        c.set_candidates([aid])
        c.confirm_pick(aid)
    c.remove_pick(1002)
    c.clear_picks()
    assert not c.picked_ids and c.store.get_match("771") == saved
    replace.assert_not_called()


def test_pick_rejected_before_unconfirmed_snapshot_reaches_gui(controller, monkeypatch):
    c, flow = controller, controller.orchestrator
    live = LiveMatchState(LivePlayerState(22, "同名#我"), game_id="991")
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: "InProgress")
    monkeypatch.setattr(flow.live, "poll_once", Mock(side_effect=[live, None, live]))
    flow.live.received_data = True
    c._apply_snapshot(flow.poll_once())
    c.set_candidates([1002])
    consumed, changed, notices = Mock(), Mock(), []
    c.offer_consumed.connect(consumed)
    c.picks_changed.connect(changed)
    c.notice.connect(notices.append)

    # 工作线程已失去身份确认，主线程仍显示上一帧。手动控制快照交付顺序。
    pending = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append((done, work())))
    c._poll()
    done, snapshot = pending.pop()
    assert snapshot.identity_unconfirmed and not c.identity_unconfirmed
    c.confirm_pick(1002)
    assert not c.picked_ids and c.candidate_ids == (1002,) and not c._consumed_offer
    consumed.assert_not_called()
    changed.assert_not_called()
    assert not notices
    done(snapshot, None)
    assert c.identity_unconfirmed and not c.picked_ids

    c._apply_snapshot(flow.poll_once())
    c.confirm_pick(1002)
    assert c.picked_ids == (1002,) and not c.has_offer
    consumed.assert_called_once()
    changed.assert_called_once()
    assert len(notices) == 1 and "拿下" in notices[0]


@pytest.mark.parametrize("delivery", ["queued_disconnect", "disconnected", "queued_reconnect"])
def test_pick_between_polls_survives_same_game_reconnect(controller, monkeypatch, delivery):
    c, flow = controller, controller.orchestrator
    live = LiveMatchState(LivePlayerState(22), elapsed_seconds=70, game_id="991")
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", Mock(side_effect=["InProgress", None, "Reconnect"]))
    monkeypatch.setattr(flow.live, "poll_once", Mock(side_effect=[live, None, live]))
    c._apply_snapshot(flow.poll_once())
    c.set_candidates([1002], automatic=True)
    pending = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append((done, work())))
    for phase in ("Disconnected", "InProgress"):
        c._poll()
        done, snapshot = pending.pop()
        if (phase, delivery) in (("Disconnected", "queued_disconnect"), ("InProgress", "queued_reconnect")):
            c.confirm_pick(1002)
        done(snapshot, None)
        assert c.phase == phase and c._match_id == "991"
        if phase == "Disconnected" and delivery == "disconnected":
            c.confirm_pick(1002)
    assert not c.has_offer and c.picked_ids == c.live_match.player.augment_ids == (1002,)
    c._apply_snapshot(MatchSnapshot("Disconnected", match_id="991", picked_augment_ids=(1002,),
                                    identity_unconfirmed=True))
    c.set_candidates([1048])
    c.confirm_pick(1048)
    assert c.picked_ids == (1002,)


def test_manual_edits_commit_before_shutdown_while_poll_is_blocked(controller, monkeypatch):
    c = controller
    flow = _settle_match(c, monkeypatch)
    started, release = Event(), Event()

    def slow_discovery():
        started.set()
        release.wait(5)
        return "EndOfGame"

    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", slow_discovery)
    # 将网络工作线程的退出预算降为零，模拟 CIM 查询超过正常退出时限。
    stop = c.tasks.stop
    monkeypatch.setattr(c.tasks, "stop", lambda close: stop(close, timeout=0))
    c._poll()
    try:
        assert started.wait(2)
        c.clear_picks()
        c.set_candidates([1048])
        c.confirm_pick(1048)
        assert c.store.get_match("771").player.augment_ids == (1048,)
        c.shutdown()
        with MatchStore(c.store.db_path) as reopened:
            assert reopened.get_match("771").player.augment_ids == (1048,)
    finally:
        release.set()
        for thread, queue in c.tasks.workers:
            thread.join(1)


def test_flush_joins_an_in_flight_settlement_before_freezing_writes(controller, monkeypatch):
    c = controller
    flow = _settle_match(c, monkeypatch)
    monkeypatch.setattr(flow.lcu, "get_eog_stats", lambda: {
        "gameId": 772, "championId": 22, "won": False,
    })
    started, release, flushed = Event(), Event(), Event()
    insert = c.store.insert_if_absent

    def slow_commit(record):
        started.set()
        release.wait(4)
        return insert(record)

    monkeypatch.setattr(c.store, "insert_if_absent", slow_commit)
    writer = Thread(target=flow.poll_once)
    flush = Thread(target=lambda: (flow.flush_writes(), flushed.set()))
    writer.start()
    try:
        assert started.wait(2)
        flush.start()
        assert not flushed.wait(.05)
    finally:
        release.set()
        writer.join(2)
        if flush.ident:
            flush.join(2)
    assert flushed.is_set() and c.store.get_match("772") is not None


def test_hidden_ocr_respects_manual_show_and_hide_while_busy(controller, monkeypatch):
    c = controller
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c.settings.auto_ocr = True
    c.main_window_hidden = True
    show = Mock()
    c.show_overlay_requested.connect(show)
    pending = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append(done))
    matches = c.matcher.match_card_texts(["尖端发明家", "泰坦的坚决", "珠光护手"])

    c.request_ocr("自动.png", automatic=True)
    pending.pop()(matches, None)
    assert len(c.recommendations) == 3
    show.assert_not_called()

    c.request_ocr("手动.png")
    c.dismiss_ocr_overlay()
    pending.pop()(matches, None)
    show.assert_not_called()

    c.request_ocr("自动.png", automatic=True)
    c.request_ocr()
    assert len(pending) == 1
    pending.pop()(matches, None)
    show.assert_called_once_with()

    c.request_ocr("手动.png")
    pending.pop()(c.matcher.match_card_texts(["", "", ""]), None)
    assert show.call_count == 2 and not c.recommendations


@pytest.mark.parametrize("source", ["cards", "titles", "crop", "file_lines", "manual_edit", "new_game"])
def test_snapshot_sync_rematches_raw_f8_text_once_in_current_context(controller, monkeypatch, tmp_path, source):
    from PIL import Image
    from hextech_aram.ocr import AugmentMatcher, OcrLine
    from hextech_aram.ui import app_controller, tasks

    c = controller
    c.main_window_hidden = True
    c._apply_snapshot(MatchSnapshot("InProgress"))
    monkeypatch.setattr(app_controller, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(app_controller, "QTimer", Mock(singleShot=lambda delay, owner, submit: submit()))
    pending = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append((work, done)))
    frame = Image.new("L", (1920, 1080))
    capture = Mock(return_value=frame)
    monkeypatch.setattr(tasks, "capture_screen", capture)
    path = None
    # 新词不在旧词典里。重复匹配旧结果的规范名无法恢复这张卡。
    names = ["蘑菇快递员", "暴击律动", "虚幻武器"]
    texts = names.copy()
    engine = Mock(spec=["recognize_image"])
    if source in ("titles", "crop"):
        texts[0] = ""
        engine = Mock()
        engine.recognize_lines.return_value = [OcrLine(name, x, 87, 80, 20)
                                               for x, name in zip((431, 786, 1141), names)]
        engine.recognize_cards_fast.return_value = [names[0] if source == "crop" else ""]
    elif source == "file_lines":
        path = tmp_path / "三行.png"
        frame.save(path)
        texts = ["", "", "", "\n".join(names)] + [""] * 7
    else:
        # 无标题定位且三卡缺一，F8 还会在同一帧比较四张整卡。
        texts.extend([""] * 4)
    engine.recognize_image.side_effect = texts
    monkeypatch.setattr(c, "ocr", engine)
    finished, notices, shown = [], [], Mock()
    c.ocr_finished.connect(finished.append)
    c.notice.connect(notices.append)
    c.show_overlay_requested.connect(shown)
    c.request_ocr(path)
    work, done = pending.pop()
    result = work()
    assert not result[0].recognized
    updated = AugmentMatcher(c.repo.get_all_augments(), extra_names=names[:1])
    c._publish_snapshot(replace(c.repo.snapshot, matcher=updated))
    if source == "manual_edit":
        c.set_candidates([1133])
    elif source == "new_game":
        c._apply_snapshot(MatchSnapshot("InProgress", game_generation=1))
    done(result, None)
    assert not c.ocr_busy and capture.call_count == int(path is None)
    assert engine.recognize_image.call_count == len(texts)
    if source in ("titles", "crop"):
        assert engine.recognize_lines.call_count == engine.recognize_cards_fast.call_count == 1
    if source in ("manual_edit", "new_game"):
        assert not finished and not shown.called
        assert c.candidate_ids == ((1133,) if source == "manual_edit" else ())
    else:
        assert len(finished) == 1 and [s.name for s in finished[0]] == names
        assert names[0] in notices[-1] and c.candidate_slots[0].known_untracked
        assert c.card_slots == (None, 1328, 1029) and c.candidate_origin == "f8"
        shown.assert_called_once_with()


def test_hud_scan_takes_priority_over_legacy_timer(controller, monkeypatch):
    c = controller
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c.settings.auto_ocr = c.settings.hud_auto_scan = True
    monkeypatch.setattr("hextech_aram.ui.app_controller.QGuiApplication", Mock(focusWindow=lambda: None))
    request = Mock()
    monkeypatch.setattr(c, "request_ocr", request)
    c._auto_timer.timeout.emit()
    request.assert_not_called()
    c.set_hud_preference("hud_auto_scan", False)
    c._auto_timer.timeout.emit()
    request.assert_called_once_with(automatic=True)
    c.hud_paused = True
    c._auto_timer.timeout.emit()
    request.assert_called_once()


def test_legacy_auto_ocr_can_refresh_an_all_untracked_offer(controller, monkeypatch):
    from hextech_aram.ui import app_controller

    c = controller
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c.settings.auto_ocr, c.settings.hud_auto_scan = True, False
    monkeypatch.setattr(app_controller, "QGuiApplication", Mock(focusWindow=lambda: None))
    monkeypatch.setattr(app_controller, "find_lol_game_window", lambda: (22, WindowRect(0, 0, 1280, 720), True))
    monkeypatch.setattr(app_controller, "QTimer", Mock(singleShot=lambda delay, owner, submit: submit()))
    pending, notices = [], []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append(done))
    c.notice.connect(notices.append)

    def poll(matches):
        c._auto_ocr()
        assert c.ocr_busy and len(pending) == 1
        pending.pop()(matches, None)
        assert not c.ocr_busy

    extras = c.matcher.match_card_texts(["心灵净化", "卡皮巴拉空投", "？？？"])
    assert all(m.known_untracked for m in extras)
    poll(extras)
    assert c.candidate_origin == "legacy" and c.has_offer and not c.candidate_ids
    poll(extras)
    assert len(notices) == 1
    ids = (1001, 1002, 1048)
    poll(c._matches_for_ids(ids))
    assert c.candidate_ids == ids and c.candidate_origin == "legacy" and len(notices) == 2
    c._auto_ocr()
    assert not pending and not c.ocr_busy


@pytest.mark.parametrize("source", ["game", "assistant", "tray", "viewer", "absent", "tiny", "closed", "switched"])
def test_manual_f8_uses_relevant_game_rect_or_primary_screen(controller, monkeypatch, source):
    from PIL import Image
    from hextech_aram.ui import app_controller, tasks

    rect = WindowRect(-1920, 40, 1280, 720)
    initial = (22, rect, source == "game")
    if source == "absent":
        initial = None
    if source == "tiny":
        initial = (22, WindowRect(0, 0, 319, 180), True)
    moved = WindowRect(-1680, 100, 1600, 900)
    latest = None if source == "closed" else (33 if source == "switched" else 22, moved, source == "game")
    monkeypatch.setattr(app_controller, "find_lol_game_window", lambda: initial)
    monkeypatch.setattr(app_controller, "QGuiApplication",
                        Mock(focusWindow=lambda: object() if source in ("assistant", "closed", "switched") else None))
    monkeypatch.setattr(app_controller, "is_assistant_foreground", lambda: source == "tray")
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: latest)
    monkeypatch.setattr(app_controller, "QTimer", Mock(singleShot=lambda delay, owner, submit: submit()))
    monkeypatch.setattr(controller.tasks, "submit", lambda group, work, done: done(work(), None))
    capture = Mock(return_value=Image.new("L", (1600, 900)))
    monkeypatch.setattr(tasks, "capture_screen", capture)
    monkeypatch.setattr(controller.ocr, "recognize_lines", None)  # 此处模拟只能整卡识别的旧引擎
    monkeypatch.setattr(controller.ocr, "recognize_image", Mock(side_effect=["尖端发明家", "泰坦的坚决", "珠光护手"]))
    states = []
    controller.capturing.connect(states.append)
    controller.request_ocr()
    if source in ("game", "assistant", "tray"):
        capture.assert_called_once_with(moved)
    else:
        capture.assert_called_once_with()
    assert states == [True, False] and len(controller.candidate_ids) == 3


@pytest.mark.parametrize("change", ["lost", "switched", "closed", "moved", "disabled", "invalid",
                                    "tiny", "hud_enabled", "paused", "capture_lost"])
def test_auto_ocr_rechecks_foreground_and_uses_current_client_rect(controller, monkeypatch, change):
    from PIL import Image
    from hextech_aram.ui import app_controller, tasks

    c = controller
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c.settings.auto_ocr = True
    c.settings.hud_auto_scan = False
    monkeypatch.setattr(app_controller, "QGuiApplication", Mock(focusWindow=lambda: None))
    first = (22, WindowRect(10, 40, 1280, 720), True)
    moved = WindowRect(-1920, 10, 1600, 900)
    second = {"lost": (22, moved, False), "switched": (33, moved, True), "closed": None,
              "moved": (22, moved, True), "disabled": first, "invalid": (22, None, True),
              "tiny": (22, WindowRect(0, 0, 160, 28), True), "hud_enabled": first, "paused": first,
              "capture_lost": first}[change]
    monkeypatch.setattr(app_controller, "find_lol_game_window", lambda: first)
    probes = []

    def recheck():
        probes.append(current_thread())
        if change == "capture_lost" and len(probes) == 2:
            return None
        return second

    monkeypatch.setattr(tasks.window_tracker, "find_lol_game_window", recheck)
    capture = Mock(return_value=Image.new("L", (1600, 900)))
    monkeypatch.setattr(tasks, "capture_screen", capture)
    monkeypatch.setattr(c.ocr, "recognize_lines", None)
    monkeypatch.setattr(c.ocr, "recognize_image", Mock(side_effect=["尖端发明家", "泰坦的坚决", "珠光护手"]))
    states = []
    c.capturing.connect(states.append)
    failed = Mock()
    c.ocr_failed.connect(failed)
    if change == "capture_lost":
        capture.side_effect = OSError("切走时桌面不可用")
    c._auto_ocr()
    assert states == [True] and c.ocr_busy
    if change == "disabled":
        c.settings.auto_ocr = False
    elif change == "hud_enabled":
        c.set_hud_preference("hud_auto_scan", True)
    elif change == "paused":
        c.hud_paused = True
    deadline = monotonic() + 2.5
    while c.ocr_busy or len(states) < 2:
        assert monotonic() < deadline
        QTest.qWait(10)
    assert states == [True, False]
    failed.assert_not_called()
    if change in ("disabled", "hud_enabled", "paused"):
        assert not probes
    else:
        assert len(probes) == (2 if change == "capture_lost" else 1) and probes[0] != main_thread()
    if change == "moved":
        capture.assert_called_once_with(moved)
        assert len(c.candidate_ids) == 3
    elif change == "capture_lost":
        capture.assert_called_once()
        assert not c.candidate_ids
    else:
        capture.assert_not_called()
        assert not c.candidate_ids


@pytest.fixture
def calibrator(app):
    controller = Mock(settings=AppSettings())
    dialog = RegionCalibrator(controller)
    dialog.show()
    app.processEvents()
    try:
        assert dialog.geometry() == app.primaryScreen().geometry()
        yield dialog
    finally:
        dialog.close()


def _drag(dialog, start, end):
    QTest.mousePress(dialog, Qt.LeftButton, pos=start)
    QTest.mouseMove(dialog, end)
    QTest.mouseRelease(dialog, Qt.LeftButton, pos=end)


def _click_toolbar(dialog, name):
    button = next(b for b in dialog.findChildren(QPushButton) if b.text().startswith(name))
    QTest.mouseClick(button, Qt.LeftButton)


def test_calibrator_drag_edge_corner_reset_and_cancel(calibrator):
    dialog = calibrator
    w, h = dialog.width(), dialog.height()
    first = dialog.card_rect(0).center().toPoint()
    _drag(dialog, first, first + QPoint(10, -12))
    assert dialog.regions[0] == pytest.approx((.232 + 10 / w, .167 - 12 / h, .166, .471))
    rect = dialog.card_rect(1)
    left = QPoint(round(rect.left()), round(rect.center().y()))
    _drag(dialog, left, left + QPoint(-8, 15))
    assert dialog.regions[1] == pytest.approx((.417 - 8 / w, .167, .166 + 8 / w, .471))
    corner = dialog.card_rect(2).bottomRight().toPoint()
    _drag(dialog, corner, corner + QPoint(17, 25))
    assert dialog.regions[2] == pytest.approx((.602, .167, .166 + 17 / w, .471 + 25 / h))
    assert dialog.controller.settings.ocr_regions == list(DEFAULT_OCR_REGIONS)
    _click_toolbar(dialog, "恢复默认")
    assert dialog.regions == list(DEFAULT_OCR_REGIONS)
    _drag(dialog, first, QPoint(3, 3))
    assert dialog.regions[0] == pytest.approx((0, 0, .166, .471))
    QTest.keyClick(dialog, Qt.Key_Escape)
    assert not dialog.isVisible() and dialog.result() == QDialog.Rejected
    dialog.controller.set_regions.assert_not_called()
    dialog.controller.notice.emit.assert_not_called()


def test_full_card_calibrator_centers_ultrawide_without_overwriting_defaults(app, monkeypatch):
    from PySide6.QtCore import QRect

    screen = Mock(geometry=lambda: QRect(0, 0, 2560, 1080))
    monkeypatch.setattr("hextech_aram.ui.region_calibrator.QGuiApplication.primaryScreen", lambda: screen)
    controller = Mock(settings=AppSettings())
    dialog = RegionCalibrator(controller)
    assert dialog.card_rect(0).left() == pytest.approx(320 + .232 * 1920)
    assert dialog.card_rect(2).right() == pytest.approx(320 + .768 * 1920)
    dialog.accept()
    controller.set_regions.assert_called_once_with(DEFAULT_OCR_REGIONS)
    custom = controller.settings.ocr_regions
    custom[0] = (.1, .2, .2, .4)
    dialog = RegionCalibrator(controller)
    assert dialog.regions == custom
    dialog.accept()
    controller.set_regions.assert_called_with(custom)


def test_full_card_calibrator_shares_game_capture_coordinates(app, monkeypatch):
    from PySide6.QtCore import QRect
    from hextech_aram.ocr.game_scanner import card_regions_for
    from hextech_aram.ui import game_hud

    screen = Mock(geometry=lambda: QRect(-3440, 0, 2293, 960), devicePixelRatio=lambda: 1.5,
                  availableGeometry=lambda: QRect(-3440, 0, 2293, 920))
    monkeypatch.setattr(game_hud, "QGuiApplication", Mock(screens=lambda: [screen]))
    rect = WindowRect(-3140, 120, 2520, 1080)
    game = Mock(return_value=(22, rect, False))
    monkeypatch.setattr(window_tracker, "find_lol_game_window", game)
    c = Mock(settings=AppSettings())
    dialog = RegionCalibrator(c)
    assert dialog.geometry() == QRect(-3240, 80, 1680, 720)
    assert tuple(dialog.regions) == card_regions_for(rect.width, rect.height, c.settings.ocr_regions)
    assert dialog.card_rect(0).left() == pytest.approx(200 + .232 * 1280)
    dialog.accept()
    c.set_regions.assert_called_once_with(DEFAULT_OCR_REGIONS)
    for unavailable in (None, (22, WindowRect(0, 0, 500, 179), True)):
        game.return_value = unavailable
        fallback = RegionCalibrator(c)
        assert fallback.geometry() == app.primaryScreen().geometry()
        fallback.reject()


@pytest.mark.parametrize("enter", [True, False], ids=["enter", "button"])
def test_calibrator_minimum_size_and_save(calibrator, enter):
    dialog = calibrator
    corner = dialog.card_rect(2).topLeft().toPoint()
    _drag(dialog, corner, dialog.card_rect(2).bottomRight().toPoint())
    x, y, width, height = dialog.regions[2]
    assert (width * dialog.width(), height * dialog.height()) == pytest.approx((40, 40))
    assert (x + width, y + height) == pytest.approx((.768, .638))
    expected = dialog.regions.copy()
    if enter:
        QTest.keyClick(dialog, Qt.Key_Return)
    else:
        _click_toolbar(dialog, "保存")
    assert not dialog.isVisible() and dialog.result() == QDialog.Accepted
    dialog.controller.set_regions.assert_called_once_with(expected)
    dialog.controller.notice.emit.assert_called_once()
