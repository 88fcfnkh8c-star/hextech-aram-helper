"""使用独立服务名和离屏窗口验证重复启动、卡片销毁，不影响桌面助手。"""

import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from shiboken6 import isValid

from hextech_aram.config import AppSettings
from hextech_aram.ui import single_instance
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.single_instance import SingleInstance
from hextech_aram.ui.theme import IconLabel, clear_layout

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_second_launch_activates_tray_and_minimized_window(app, tmp_path, monkeypatch):
    name = f"hextech-test-{uuid4().hex}"
    first = SingleInstance(name)
    assert first.start()
    controller = AppController(offline=True, settings_path=tmp_path / "settings.json",
                               db_path=tmp_path / "history.db", icon_dir=tmp_path / "icons")
    monkeypatch.setattr(controller, "_start_polling", lambda: None)
    controller.set_close_action("tray")
    window = MainWindow(controller, register_hotkeys=False)
    first.activated.connect(window.open_main)
    monkeypatch.setattr(single_instance, "SingleInstance", lambda: SingleInstance(name))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", ["run.py"])
    main = runpy.run_path(str(ROOT / "run.py"))["main"]
    monkeypatch.setitem(main.__globals__, "load_settings", AppSettings)
    monkeypatch.setitem(main.__globals__, "DataRepository", Mock(side_effect=AssertionError("重复加载数据")))
    try:
        window.show()
        window.close()
        assert not window.isVisible()
        assert main(single_instance=True) == 0
        assert window.isVisible() and not controller.main_window_hidden
        window.showMinimized()
        assert main(single_instance=True) == 0
        assert window.isVisible() and not window.isMinimized()
    finally:
        first.close()
        window.quit_application()


def test_two_processes_after_crash_have_one_listener_and_one_activation():
    name = f"hextech-test-{uuid4().hex}"
    script = """
import os, sys
sys.path.insert(0, "src")
from PySide6.QtCore import QCoreApplication, QTimer
from hextech_aram.ui.single_instance import SingleInstance
app = QCoreApplication([])
instance = SingleInstance(sys.argv[1])
if not instance.start():
    print("secondary")
elif len(sys.argv) > 2:
    os._exit(0)
else:
    instance.activated.connect(app.quit)
    QTimer.singleShot(6000, lambda: app.exit(1))
    assert app.exec() == 0
    instance.close()
    print("primary")
"""
    cmd = [sys.executable, "-B", "-c", script, name]
    try:
        subprocess.run([*cmd, "crash"], cwd=ROOT, check=True, timeout=10)
        with (subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE) as first,
              subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE) as second):
            roles = [proc.communicate(timeout=10)[0].strip() for proc in (first, second)]
            assert first.returncode == second.returncode == 0
            assert sorted(roles) == [b"primary", b"secondary"]
    finally:
        QLocalServer.removeServer(name)


def test_pipe_is_scoped_to_user_and_login_session(monkeypatch):
    import ctypes

    session_id = [1]

    def get_session(pid, output):
        assert pid == os.getpid()
        output._obj.value = session_id[0]
        return 1

    if os.name == "nt":
        monkeypatch.setattr(ctypes.windll.kernel32, "ProcessIdToSessionId", get_session)
    monkeypatch.setenv("SESSIONNAME", "1")
    monkeypatch.setattr(os, "getlogin", lambda: "第一位 用户")
    name = single_instance._server_name()
    assert name.isascii() and name == single_instance._server_name()
    session_id[0] = 2
    monkeypatch.setenv("SESSIONNAME", "2")
    other_session = single_instance._server_name()
    monkeypatch.setattr(os, "getlogin", lambda: "第二位 用户")
    assert len({name, other_session, single_instance._server_name()}) == 3


@pytest.mark.parametrize("reply", [b"", b"NO", None])
def test_missing_ack_retries_and_takes_over_only_after_server_closes(app, monkeypatch, reply):
    name = f"hextech-test-{uuid4().hex}"
    server = QLocalServer()
    assert server.listen(name)
    monkeypatch.setattr(single_instance, "_ACK_TIMEOUT_MS", 100)
    received = []

    def accept():
        peer = server.nextPendingConnection()

        def read():
            if peer.bytesAvailable() < len(b"ACTIVATE"):
                return
            received.append(bytes(peer.readAll()))
            if reply is None:
                # 保持连接直至客户端超时，再让出监听权。
                QTimer.singleShot(125, server.close)
            else:
                if reply:
                    peer.write(reply)
                peer.disconnectFromServer()
                server.close()

        peer.readyRead.connect(read)
        read()

    server.newConnection.connect(accept)
    second = SingleInstance(name)
    try:
        assert second.start() and second._server.isListening()
        assert received == [b"ACTIVATE"] and not server.isListening()
    finally:
        server.close()
        second.close()


def test_exit_while_handling_activation_never_sends_success(app):
    name = f"hextech-test-{uuid4().hex}"
    first, second = SingleInstance(name), SingleInstance(name)
    try:
        assert first.start()
        first.activated.connect(first.close)
        assert second.start()
        assert second._server.isListening() and not first._server.isListening()
    finally:
        first.close()
        second.close()


def test_exit_between_opening_pipe_and_connecting_is_retried(app, monkeypatch):
    instance = SingleInstance(f"hextech-test-{uuid4().hex}")
    connect = instance._connect_or_listen
    attempts = []

    def connect_during_exit():
        attempts.append(True)
        if len(attempts) == 1:
            raise ConnectionError("原实例关闭管道")
        return connect()

    monkeypatch.setattr(instance, "_connect_or_listen", connect_during_exit)
    try:
        assert instance.start() and len(attempts) == 2
    finally:
        instance.close()


def test_exit_releases_listener_before_nested_shutdown_loop(app, tmp_path, monkeypatch):
    instance = SingleInstance(f"hextech-test-{uuid4().hex}")
    assert instance.start()
    c = AppController(offline=True, demo=True, settings_path=tmp_path / "settings.json",
                      db_path=tmp_path / "db", icon_dir=tmp_path / "icons")
    window = MainWindow(c, register_hotkeys=False, instance=instance)
    shutdown = c.shutdown
    listening = []

    def stop():
        listening.append(instance._server.isListening())
        shutdown()

    monkeypatch.setattr(c, "shutdown", stop)
    c.set_close_action("tray")
    window.show()
    window.close()
    assert instance._server.isListening()  # 隐藏到托盘仍可被唤醒
    window.quit_application()
    assert listening == [False]


def test_hidden_and_discarded_icon_ignores_downloads_and_reload(app):
    class Controller(QObject):
        icon_ready = Signal(str, int, str)
        data_changed = Signal()

    controller = Controller()
    controller.repo = SimpleNamespace(get_item=lambda _: SimpleNamespace(name="装备"))
    controller.cached_icon = Mock(return_value=None)
    controller.request_icon = Mock(return_value=None)
    card = QWidget()
    layout = QVBoxLayout(card)
    icon = IconLabel(controller, "item", 42)
    layout.addWidget(icon)
    ready = ("item", 42, str(ROOT / "assets" / "hextech_emblem.png"))
    card.show()
    card.hide()
    controller.icon_ready.emit(*ready)
    controller.data_changed.emit()
    assert controller.request_icon.call_count == 1 and icon.text() == "装"
    card.show()
    controller.data_changed.emit()
    assert controller.request_icon.call_count == 3
    controller.icon_ready.emit(*ready)
    assert not icon.pixmap().isNull()
    icon.set_icon(42)
    clear_layout(layout)
    controller.icon_ready.emit(*ready)
    controller.data_changed.emit()
    assert controller.request_icon.call_count == 4 and icon.text() == "装"
    app.sendPostedEvents(icon, QEvent.DeferredDelete)
    assert not isValid(icon)
    # 模拟断开前已经入队的旧回调。
    icon._ready(*ready)
    icon._load()
    assert controller.request_icon.call_count == 4
    pending = IconLabel(controller, "item", 42)
    pending.show()
    pending.deleteLater()
    controller.icon_ready.emit(*ready)
    controller.data_changed.emit()
    assert controller.request_icon.call_count == 5 and pending.text() == "装"
    app.sendPostedEvents(pending, QEvent.DeferredDelete)
    card.close()
