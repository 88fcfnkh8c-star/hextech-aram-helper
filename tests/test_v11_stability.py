"""v1.1 成品图标、配置迁移和实机连接界面的集成回归。"""

import json
import os
import runpy
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event, current_thread, main_thread
from time import monotonic
from unittest.mock import Mock

import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from hextech_aram.config import ASSETS_DIR, DEFAULT_UPDATE_SOURCE, AppSettings
from hextech_aram.models import LiveMatchState, LivePlayerState
from hextech_aram.monitor import LcuClient, LiveClientMonitor, MatchSnapshot, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.theme import AMBER, MUTED, apply_theme


def test_emblem_cutout_and_all_icon_frames():
    with Image.open(ASSETS_DIR / "hextech_emblem.png") as image:
        assert image.size == (256, 256) and image.mode == "RGBA"
        alpha = image.getchannel("A")
        assert all(alpha.getpixel((x, y)) == 0 for x in (0, 255) for y in (0, 255))
        assert alpha.crop((103, 100, 153, 156)).getextrema() == (255, 255)
        assert alpha.getpixel((42, 128)) == 255 and alpha.getpixel((49, 128)) == 0
        left, top, right, bottom = alpha.getbbox()
        assert all(7 <= margin <= 12 for margin in (left, top, 256 - right, 256 - bottom))
        assert any(0 < a < 255 for a in alpha.get_flattened_data())
        with Image.open(ASSETS_DIR / "hextech_icon.ico") as icon:
            assert icon.ico.sizes() == {(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)}
            for size in icon.ico.sizes():
                frame = icon.ico.getimage(size)
                assert frame.mode == "RGBA" and frame.size == size
                assert frame.getpixel((0, 0))[3] == 0
                assert frame.getpixel((size[0] // 2, size[1] // 2))[3] == 255
            assert icon.ico.getimage(image.size).tobytes() == image.tobytes()


def test_flood_fill_keeps_enclosed_black_and_removes_exterior_on_all_sides(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    build = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/build_release.py"))
    # 四条金边贯穿图像，分割出四个从角落和四个只能从边缘进入的外部黑区。
    with Image.new("RGB", (384, 384), "black") as source:
        for start in (96, 256):
            source.paste("gold", (start, 0, start + 32, 384))
            source.paste("gold", (0, start, 384, start + 32))
        source.paste((1, 5, 15), (144, 144, 240, 240))
        source.save(tmp_path / "hextech_emblem_raw.jpg", quality=100, subsampling=0)
    build["prepare_brand_assets"](tmp_path)
    with Image.open(tmp_path / "hextech_emblem.png") as image:
        assert image.getpixel((128, 128))[3] == 255
        assert max(image.getpixel((128, 128))[:3]) < 18
        for x in (32, 128, 224):
            for y in (32, 128, 224):
                if (x, y) != (128, 128):
                    assert image.getpixel((x, y))[3] == 0


@pytest.mark.parametrize("flag", [None, False, True, "true", 1])
def test_migrate_demo_and_empty_update_source(tmp_path, flag):
    path = tmp_path / "settings.json"
    old = {"demo_mode": True, "update_source": "", "band": "high"}
    if flag is not None:
        old["update_source_disabled"] = flag
    path.write_text(json.dumps(old), encoding="utf-8")
    s = AppSettings.load(path)
    assert not s.demo_mode and s.band == "high"
    assert s.update_source_disabled
    assert s.update_source == ""
    s.demo_mode = True
    s.save(path)
    assert json.loads(path.read_text(encoding="utf-8"))["demo_mode"] is False
    assert s.demo_mode and AppSettings.load(path) == replace(s, demo_mode=False)


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    apply_theme(application)
    return application


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    c = AppController(offline=True, settings_path=tmp_path / "settings.json",
                      db_path=tmp_path / "test.db", icon_dir=tmp_path / "icons", demo=True)
    monkeypatch.setattr(c, "_poll", Mock())
    monkeypatch.setattr(c.orchestrator, "poll_once", lambda: MatchSnapshot("Disconnected"))
    c.settings.hide_main_on_game_start = False
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        app.processEvents()
        yield w
    finally:
        w.quit_application()
        app.processEvents()


def test_demo_banner_resumes_real_polling_and_status_updates_without_phase_change(window):
    c = window.controller
    assert c.demo and not c._poll_timer.isActive()
    assert "演练模式中（已暂停真实游戏监控）" in window.connection_label.text()
    assert window.connection_action.isVisible() and window.connection_action.text() == "切回实机"
    window.connection_action.click()
    assert not c.demo and c._poll_timer.isActive()
    c._poll.assert_called_once()
    c._apply_snapshot(MatchSnapshot("Disconnected", client_window_detected=True))
    assert "检测到客户端启动中" in window.connection_label.text()
    lobby = MatchSnapshot("Lobby", client_window_detected=True, lcu_connected=True)
    c._apply_snapshot(lobby)
    c._apply_snapshot(replace(lobby, summoner_name="实机玩家"))
    assert window.connection_label.text() == "已连接英雄联盟 · 实机玩家"
    c._apply_snapshot(MatchSnapshot("InProgress", is_loading=True))
    assert "正在加载对局" in window.connection_label.text()
    assert not window.hud_monitor.timer.isActive()
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=LiveMatchState(LivePlayerState(22))))
    assert "已进入对局" in window.connection_label.text() and window.hud_monitor.timer.isActive()
    c.set_demo(True)
    c.set_opacity(.8)
    assert c.demo and not AppSettings.load(c.settings_path).demo_mode


def test_update_source_explicit_disable_then_restore(window):
    c, view = window.controller, window.settings_view
    view.update_source.clear()
    view.update_source.editingFinished.emit()
    s = AppSettings.load(c.settings_path)
    assert s.update_source_disabled and not s.update_source
    view.reset_update_source.click()
    s = AppSettings.load(c.settings_path)
    assert not s.update_source_disabled and s.update_source == DEFAULT_UPDATE_SOURCE


def test_diagnostic_card_checks_five_items_off_thread_without_capturing(window, monkeypatch):
    view, c = window.settings_view, window.controller
    game = 42, WindowRect(-2560, 0, 2560, 1080), False
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: game)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: game)
    monkeypatch.setattr(LiveClientMonitor, "is_connected", lambda _: False)
    path = r"D:\英雄联盟\LeagueClient\lockfile"
    monkeypatch.setattr(LcuClient, "diagnose", lambda _: {
        "connected": True, "summoner_name": "玩家甲", "lockfiles": [path], "phase": "Lobby", "error": "",
        "auth_source": "进程命令行", "empty_lockfiles": [path],
    })
    probes = []

    def recognize(sample):
        probes.append((current_thread(), sample.getextrema()))
        return ""

    def wait_for_results():
        start = monotonic()
        while c.diagnostics_busy:
            assert monotonic() - start < 3
            QTest.qWait(10)
        assert view.refresh_diagnostics.isEnabled()

    monkeypatch.setattr(c.ocr, "recognize_image", recognize)
    window.connection_action.click()
    assert not c.demo
    window.connection_action.click()
    assert window.settings_dialog.isVisible() and view.diagnostic_card.isVisible()
    wait_for_results()
    rows = view.diagnostic_rows
    assert set(rows) == {"client", "lcu", "game", "live", "ocr"}
    assert "已检测到" in rows["client"].text()
    assert "玩家甲" in rows["lcu"].text() and path in rows["lcu"].toolTip()
    assert "当前认证来源：进程命令行" in rows["lcu"].text()
    assert f"发现的候选文件：\n{path}（空文件）" in rows["lcu"].toolTip()
    assert "2560 × 1080" in rows["game"].text()
    assert AMBER in rows["live"].styleSheet() and "加载" in rows["live"].text()
    assert "已就绪" in rows["ocr"].text()
    assert len(probes) == 1 and probes[0][0] != main_thread() and probes[0][1] == (255, 255)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(c.ocr, "recognize_image", Mock(side_effect=RuntimeError("缺少中文语言功能")))
    view.refresh_diagnostics.click()
    wait_for_results()
    assert MUTED in rows["live"].styleSheet() and MUTED in rows["game"].styleSheet()
    assert "缺少中文" in rows["ocr"].text() and AMBER in rows["ocr"].styleSheet()
    assert "玩家甲" in rows["lcu"].text()


def test_showing_settings_or_returning_to_hud_runs_one_fresh_diagnosis(window, monkeypatch):
    c, view, dialog = window.controller, window.settings_view, window.settings_dialog
    clock = Mock(return_value=10.)
    monkeypatch.setattr("hextech_aram.ui.views.settings_view.monotonic", clock)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(LiveClientMonitor, "is_connected", lambda _: False)
    monkeypatch.setattr(LcuClient, "diagnose", lambda _: {
        "connected": False, "lockfiles": [], "error": "等待客户端",
    })
    recognize = Mock(return_value="")
    monkeypatch.setattr(c.ocr, "recognize_image", recognize)
    results = []
    c.diagnostics_ready.connect(results.append)

    def check_finished(count):
        deadline = monotonic() + 1
        while c.diagnostics_busy:
            assert monotonic() < deadline
            QTest.qWait(5)
        assert len(results) == recognize.call_count == count
        assert len(results[-1]) == 5 and view.refresh_diagnostics.isEnabled()
        assert all("检测中" not in row.text() and "未检测" not in row.text()
                   for row in view.diagnostic_rows.values())
        assert "#59E3A0" in view.diagnostic_rows["ocr"].styleSheet()
        assert MUTED in view.diagnostic_rows["lcu"].styleSheet()

    assert not results and not c.diagnostics_busy
    window.settings_button.click()
    assert dialog.isVisible() and c.diagnostics_busy
    check_finished(1)
    dialog.hide()
    dialog.show()
    view.open_diagnostics()
    assert not c.diagnostics_busy and len(results) == 1
    view.tabs.setCurrentIndex(1)
    dialog.hide()
    clock.return_value += 1
    dialog.show()
    assert not c.diagnostics_busy
    view.tab_group.button(0).click()
    assert all(MUTED in row.styleSheet() and not row.toolTip() for row in view.diagnostic_rows.values())
    check_finished(2)
    clock.return_value += 1
    dialog.close()
    window.connection_action.click()  # 从演练切回实机。
    window.connection_action.click()
    window.connection_action.click()
    check_finished(3)


def test_diagnostics_show_fast_results_while_slow_probe_finishes(window, monkeypatch):
    c, view = window.controller, window.settings_view
    entered, release = Event(), Event()

    def delayed(sample):
        entered.set()
        release.wait(3)

    monkeypatch.setattr(c.ocr, "recognize_image", delayed)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(LiveClientMonitor, "is_connected", lambda _: True)
    monkeypatch.setattr(LcuClient, "diagnose", Mock(side_effect=OSError("本机连接中断")))
    rows = view.diagnostic_rows
    try:
        window.open_settings()
        assert entered.wait(1) and not view.refresh_diagnostics.isEnabled()
        deadline = monotonic() + 1
        while "响应较慢" not in rows["ocr"].text():
            assert monotonic() < deadline
            QTest.qWait(5)
        assert c.diagnostics_busy and AMBER in rows["ocr"].styleSheet()
        assert "已连接" in rows["live"].text() and "#59E3A0" in rows["live"].styleSheet()
        assert "失败" in rows["lcu"].text() and AMBER in rows["lcu"].styleSheet()
        assert all(MUTED in rows[key].styleSheet() for key in ("client", "game"))
    finally:
        release.set()
    deadline = monotonic() + 1
    while c.diagnostics_busy:
        assert monotonic() < deadline
        QTest.qWait(5)
    assert "已就绪" in rows["ocr"].text() and view.refresh_diagnostics.isEnabled()
