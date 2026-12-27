"""桌面入口只允许一个实例注册热键，后续启动通过本地管道唤醒它。"""

import getpass
import hashlib
import os

from PySide6.QtCore import QDir, QEventLoop, QLockFile, QObject, QTimer, Signal, Slot
from PySide6.QtNetwork import QLocalServer, QLocalSocket

_ACTIVATE = b"ACTIVATE"
_ACK = b"OK"
_ACK_TIMEOUT_MS = 3000


def _server_name():
    """管道和启动锁使用相同的用户及登录会话范围，名称不包含明文账户。"""
    session = os.environ.get("SESSIONNAME", "")
    if os.name == "nt":
        import ctypes

        session_id = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)):
            session = str(session_id.value)
    try:
        user = os.getlogin()
    except OSError:
        user = getpass.getuser()
    scope = "\0".join((os.environ.get("USERDOMAIN", ""), user, session))
    return "hextech-aram-helper-v1-" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:24]


SERVER_NAME = _server_name()


def _allow_foreground(socket):
    """Windows 上由刚刚被用户启动的进程授权原实例切到前台。"""
    if os.name == "nt":
        import ctypes

        pid = ctypes.c_ulong()
        pipe = ctypes.c_void_p(socket.socketDescriptor())
        if (ctypes.windll.kernel32.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid))
                and pid.value != os.getpid()):
            ctypes.windll.user32.AllowSetForegroundWindow(pid)


class SingleInstance(QObject):
    activated = Signal()

    def __init__(self, name=SERVER_NAME):
        super().__init__()
        self.name = name
        self._closing = False
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.UserAccessOption)
        self._server.newConnection.connect(self._accept)

    def start(self) -> bool:
        """只有收到唤醒确认才返回 False。原实例正在退出时重新竞争监听权。"""
        for delay in (0, 80, 200, 400):
            if delay:
                loop = QEventLoop()
                QTimer.singleShot(delay, loop.quit)
                loop.exec(QEventLoop.ExcludeUserInputEvents)
            if self._closing:
                raise RuntimeError("助手正在退出")
            try:
                socket = self._connect_or_listen()
            except ConnectionError:
                # 旧主进程也可能恰好在打开管道和确认连接之间退出。
                continue
            if socket is None:
                return True
            try:
                if self._activate(socket):
                    return False
            finally:
                socket.abort()
        raise RuntimeError("正在运行的助手未确认唤醒，请稍后重试")

    def _connect_or_listen(self):
        # Windows 允许多个服务监听同一命名管道，需串行化探测与创建。
        guard = QLockFile(QDir.temp().filePath(f"{self.name}.lock"))
        if not guard.tryLock(2000):
            raise RuntimeError("无法取得助手启动锁")
        try:
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if socket.waitForConnected(500):
                return socket
            if socket.error() in (QLocalSocket.PeerClosedError, QLocalSocket.SocketTimeoutError,
                                  QLocalSocket.ConnectionError):
                raise ConnectionError(socket.errorString())
            if socket.error() == QLocalSocket.ConnectionRefusedError:
                # 仅清理崩溃后留下、已明确拒绝连接的文件系统套接字。
                QLocalServer.removeServer(self.name)
            elif socket.error() != QLocalSocket.ServerNotFoundError:
                raise RuntimeError(f"无法连接助手进程：{socket.errorString()}")
            if not self._server.listen(self.name):
                raise RuntimeError(f"无法监听助手启动请求：{self._server.errorString()}")
            return None
        finally:
            guard.unlock()

    @staticmethod
    def _activate(socket):
        _allow_foreground(socket)
        # Windows 管道可能在读到消息前断开，断开本身不代表原窗口已经恢复。
        loop = QEventLoop()
        socket.setReadBufferSize(len(_ACK) + 1)
        socket.readyRead.connect(lambda: loop.quit() if socket.bytesAvailable() >= len(_ACK) else None)
        socket.disconnected.connect(loop.quit)
        if socket.write(_ACTIVATE) != len(_ACTIVATE):
            return False
        if socket.state() != QLocalSocket.UnconnectedState and socket.bytesAvailable() < len(_ACK):
            QTimer.singleShot(_ACK_TIMEOUT_MS, loop, loop.quit)
            loop.exec(QEventLoop.ExcludeUserInputEvents)
        return bytes(socket.readAll()) == _ACK

    def close(self):
        self._closing = True
        self._server.close()
        for socket in self._server.findChildren(QLocalSocket):
            socket.abort()

    @Slot()
    def _accept(self):
        while socket := self._server.nextPendingConnection():
            socket.setReadBufferSize(len(_ACTIVATE) + 1)
            socket.disconnected.connect(socket.deleteLater)
            QTimer.singleShot(2000, socket, socket.deleteLater)
            socket.readyRead.connect(self._read)
            self._handle(socket)

    @Slot()
    def _read(self):
        self._handle(self.sender())

    def _handle(self, socket):
        if self._closing:
            socket.abort()
            return
        if socket.bytesAvailable() >= len(_ACTIVATE):
            message = bytes(socket.readAll())
            if message == _ACTIVATE:
                self.activated.emit()
                if not self._closing:
                    socket.write(_ACK)
                    socket.flush()
            socket.disconnectFromServer()
