"""只模拟网络返回与最终启动脚本，实际运行 Qt 定时器、后台队列和本地包校验。"""

import hashlib
import os
import sys
import zipfile
from threading import Event, current_thread, main_thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from hextech_aram import updater
from hextech_aram.config import DEFAULT_UPDATE_SOURCE, AppSettings
from hextech_aram.data.repository import DataRepository
from hextech_aram.monitor import MatchSnapshot
from hextech_aram.ui import app_controller
from hextech_aram.updater import ReleaseInfo


@pytest.fixture
def controller(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    c = app_controller.AppController(
        repo=DataRepository(tmp_path / "cache"), settings=AppSettings(auto_sync_data=False),
        settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db", icon_dir=tmp_path / "icons",
    )
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    try:
        yield c
    finally:
        c.shutdown()
        app.processEvents()
        assert not c._startup_timer.isActive() and not c._update_timer.isActive()


def wait_for(condition):
    deadline = monotonic() + 5
    while not condition():
        assert monotonic() < deadline, "等待后台检查或安装任务超时"
        QApplication.processEvents()
        sleep(.01)


def test_update_timers_follow_preferences_and_mode(controller, monkeypatch):
    c = controller
    checks = []
    monkeypatch.setattr(c, "check_app_update", lambda *, silent: checks.append(silent))
    c.start(register_hotkeys=False)
    assert c._startup_timer.isActive() and c._startup_timer.interval() == 3000
    assert c._update_timer.isActive() and c._update_timer.interval() == 30 * 60_000
    c._startup_timer.start(1)
    wait_for(lambda: checks)
    c._update_timer.timeout.emit()
    assert checks == [True, True]
    for enabled, source in ((False, DEFAULT_UPDATE_SOURCE), (True, "")):
        c.set_update_preferences(enabled, source)
        assert not c._update_timer.isActive()
        c._startup_checks()
        c._update_timer.timeout.emit()
        assert len(checks) == 2
    c.set_update_preferences(True, DEFAULT_UPDATE_SOURCE, 5)
    assert c._update_timer.isActive() and c._update_timer.interval() == 5 * 60_000
    assert AppSettings.load(c.settings_path).app_update_check_minutes == 5
    c.set_demo(True)
    assert not c._update_timer.isActive()
    c.set_demo(False)
    assert c._startup_timer.isActive() and c._update_timer.isActive()


def test_game_defers_only_latest_update_and_manual_check_can_restore_it(controller, monkeypatch):
    c = controller
    older, newer = ReleaseInfo("0.4.0"), ReleaseInfo("0.5.0")
    replies = iter([older, newer, older, newer, older, newer, newer, newer])
    monkeypatch.setattr(c.updater, "check_for_update", lambda source: next(replies))
    updates = []
    c.update_available.connect(updates.append)
    c._apply_snapshot(MatchSnapshot("InProgress"))
    for _ in range(3):
        c.check_app_update(silent=True)
        wait_for(lambda: not c.update_busy)
        assert not updates and c.available_update is None
    c._apply_snapshot(MatchSnapshot("EndOfGame"))
    assert updates == [newer] and c.available_update == newer
    c._apply_snapshot(MatchSnapshot("Lobby"))
    for _ in range(2):
        c.check_app_update(silent=True)
        wait_for(lambda: not c.update_busy)
    assert updates == [newer]
    c.ignore_update(newer)
    c.check_app_update(silent=True)
    wait_for(lambda: not c.update_busy)
    assert updates == [newer, None]
    c.check_app_update()
    wait_for(lambda: not c.update_busy)
    assert updates == [newer, None, newer]
    c.set_update_preferences(True, "another/repo")
    c.check_app_update(silent=True)
    wait_for(lambda: not c.update_busy)
    assert updates == [newer, None, newer, None]


def test_disabling_checks_drops_pending_and_late_results(controller, monkeypatch):
    c = controller
    monkeypatch.setattr(c.updater, "check_for_update", lambda source: ReleaseInfo("0.4.0"))
    updates = []
    c.update_available.connect(updates.append)
    c._apply_snapshot(MatchSnapshot("InProgress"))
    c.check_app_update(silent=True)
    wait_for(lambda: not c.update_busy)
    c.check_app_update(silent=True)
    c.set_update_preferences(True, "")
    wait_for(lambda: not c.update_busy)
    c._apply_snapshot(MatchSnapshot("Lobby"))
    assert not updates and not c.available_update


def test_local_update_in_source_mode_never_starts_installation(controller, tmp_path):
    c = controller
    notices = []
    c.notice.connect(notices.append)
    c.install_local_update(tmp_path / "本地包.zip")
    assert not c.update_busy and "绿色便携版" in c.update_status and notices == [c.update_status]


@pytest.mark.parametrize("valid", [True, False])
def test_offline_portable_update_validates_before_launch(controller, tmp_path, monkeypatch, valid,
                                                        portable_files):
    c = controller
    c.offline = True
    c.start(register_hotkeys=False)
    assert not c._startup_timer.isActive() and not c._update_timer.isActive()
    package = tmp_path / "本地包.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("绿色版/HextechAramHelper.exe", b"test program")
        for name, content in portable_files.items():
            archive.writestr("绿色版/" + name, content)
    digest = hashlib.sha256(package.read_bytes()).hexdigest() if valid else "0" * 64
    package.with_suffix(".zip.sha256").write_text(digest, encoding="utf-8")
    events = []
    verify = c.updater.verify_local_update_zip

    def verify_in_worker(path):
        assert current_thread() != main_thread()
        events.append("校验")
        return verify(path)

    def launch(script):
        assert current_thread() != main_thread()
        assert (script.parent / "stage/HextechAramHelper.exe").read_bytes() == b"test program"
        assert c.orchestrator._writes_paused
        events.append("启动")

    monkeypatch.setattr(c.updater, "verify_local_update_zip", verify_in_worker)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(app_controller, "APP_DIR", tmp_path)
    monkeypatch.setattr(app_controller, "launch_updater_script", launch)
    monkeypatch.setattr(app_controller, "QCoreApplication", SimpleNamespace(quit=lambda: events.append("退出")))
    c.install_local_update(package)
    wait_for(lambda: not c.update_busy or "退出" in events)
    if valid:
        assert events == ["校验", "启动", "退出"]
    else:
        assert events == ["校验"] and "SHA-256" in c.update_status
        assert not (tmp_path / "data/updates").exists()


def test_failed_installer_launch_resumes_match_writes(controller, monkeypatch, tmp_path):
    c = controller
    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(c.updater, "stage_and_apply_portable_update", Mock(return_value=tmp_path / "run.ps1"))
    events = []

    def fail(script):
        events.append(c.orchestrator._writes_paused)
        raise OSError("无法启动")

    monkeypatch.setattr(app_controller, "launch_updater_script", fail)
    c._prepare_update(lambda: tmp_path / "test.zip")
    wait_for(lambda: "无法启动" in c.update_status)
    assert events == [True] and not c.orchestrator._writes_paused
    assert "无法启动" in c.update_status and not c.closed


def test_gui_processes_timer_while_updater_waits_for_ready(controller, monkeypatch, tmp_path):
    c = controller
    script = tmp_path / "apply_update.ps1"
    process = Mock()
    process.poll.return_value = None
    waiting, release = Event(), Event()
    events = []

    def start(*args, **kwargs):
        if current_thread() == main_thread():
            raise OSError("主线程不能等待更新脚本")
        assert c.orchestrator._writes_paused
        return process

    def wait_for_marker(_):
        waiting.set()
        assert release.wait(5)

    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(c.updater, "verify_local_update_zip", lambda path: path)
    monkeypatch.setattr(c.updater, "stage_and_apply_portable_update", Mock(return_value=script))
    monkeypatch.setattr(updater.subprocess, "Popen", start)
    monkeypatch.setattr(updater, "time", SimpleNamespace(monotonic=lambda: 0, sleep=wait_for_marker))
    monkeypatch.setattr(app_controller, "QCoreApplication", SimpleNamespace(quit=lambda: events.append("quit")))
    c.quit_requested.connect(lambda: events.append(current_thread()))
    c.notice.connect(events.append)
    try:
        c.install_local_update(tmp_path / "test.zip", confirm_unverified=lambda _: True)
        wait_for(lambda: waiting.is_set() or events)
        QTimer.singleShot(0, lambda: events.append("timer"))
        wait_for(lambda: "timer" in events)
        assert events == ["timer"] and c.update_busy and c.orchestrator._writes_paused
    finally:
        script.with_name("ready.ok").touch()
        release.set()
    wait_for(lambda: "quit" in events)
    assert events == ["timer", main_thread(), "quit"] and c.orchestrator._writes_paused


@pytest.mark.parametrize("exit_code", [0, 1, None])
def test_updater_must_be_alive_and_ready_before_gui_quits(controller, monkeypatch, tmp_path, exit_code):
    c = controller
    script = tmp_path / "apply_update.ps1"
    process = Mock()
    process.poll.return_value = exit_code
    notices, quits = [], []
    c.notice.connect(notices.append)
    c.quit_requested.connect(lambda: quits.append("requested"))
    monkeypatch.setattr(app_controller, "QCoreApplication", SimpleNamespace(quit=lambda: quits.append("quit")))
    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(c.updater, "stage_and_apply_portable_update", Mock(return_value=script))
    monkeypatch.setattr(updater, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 3])))

    def start(*args, **kwargs):
        assert c.orchestrator._writes_paused
        if exit_code == 0:  # 进程已退出时，即使留下标记也不能继续。
            script.with_name("ready.ok").touch()
        return process

    monkeypatch.setattr(updater.subprocess, "Popen", start)
    c._prepare_update(lambda: tmp_path / "test.zip")
    wait_for(lambda: bool(notices))
    assert notices == [c.update_status] and not c.update_busy
    assert not quits and not c.closed and not c.orchestrator._writes_paused
    if exit_code is None:
        assert "就绪超时" in c.update_status
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
    else:
        assert f"提前退出，退出码 {exit_code}" in c.update_status
        process.terminate.assert_not_called()


@pytest.mark.parametrize("accept", [False, True])
def test_missing_checksum_warning_requires_explicit_consent(controller, tmp_path, monkeypatch, accept):
    from hextech_aram.ui.views.settings_view import SettingsView

    path = tmp_path / "无摘要.zip"
    view = SettingsView(controller)
    prepare = Mock()
    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(controller, "_prepare_update", prepare)
    controller.install_local_update(path)
    prepare.assert_not_called()

    def answer(box):
        assert box.icon() == QMessageBox.Warning and box.defaultButton().text() == "取消"
        assert "未附带校验文件，仅限可信来源" in box.text()
        assert str(path) in box.informativeText()
        role = QMessageBox.AcceptRole if accept else QMessageBox.RejectRole
        next(b for b in box.buttons() if box.buttonRole(b) == role).click()

    monkeypatch.setattr(QMessageBox, "exec", answer)
    controller.install_local_update(path, confirm_unverified=view._confirm_unverified)
    assert prepare.call_count == int(accept) and controller.update_busy == accept
    view.close()


def test_selected_checksum_pinned_even_if_removed_before_install(controller, tmp_path, monkeypatch):
    path = tmp_path / "本地.zip"
    sidecar = path.with_suffix(".sha256")
    deny = Mock(return_value=False)
    prepare = Mock()
    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(controller, "_prepare_update", prepare)
    sidecar.write_text("错误", encoding="utf-8")
    controller.install_local_update(path, confirm_unverified=deny)
    assert not controller.update_busy and "SHA-256" in controller.update_status
    prepare.assert_not_called()
    sidecar.write_text("a" * 64)
    controller.install_local_update(path, confirm_unverified=deny)
    sidecar.unlink()
    deny.assert_not_called()
    assert prepare.call_args.args[1] == "a" * 64
