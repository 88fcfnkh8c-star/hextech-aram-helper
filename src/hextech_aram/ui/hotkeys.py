"""Windows 消息循环上的全局快捷键。注册与注销均在 Qt 主线程完成。"""

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

from ..config import parse_hotkey

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000


class GlobalHotkeys(QAbstractNativeEventFilter):
    def __init__(self, ocr, overlay, hide=None):
        super().__init__()
        self.actions = (ocr, overlay, hide) if hide is not None else (ocr, overlay)
        self.enabled = True
        self._bindings = {}
        self._registered = {}
        self._api = None
        if sys.platform == "win32":
            api = ctypes.WinDLL("user32", use_last_error=True)
            api.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            api.RegisterHotKey.restype = wintypes.BOOL
            api.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            api.UnregisterHotKey.restype = wintypes.BOOL
            self._api = api

    def reload(self, ocr: str, overlay: str, hide: str = "F10") -> str:
        names = (ocr, overlay, hide)[:len(self.actions)]
        try:
            keys = [parse_hotkey(name) for name in names]
        except ValueError as exc:
            return str(exc)
        if len(set(keys)) != len(keys):
            return "识别、浮窗和隐藏不能使用相同的快捷键"
        if not self.enabled:
            return ""
        if self._api is None:
            return "全局快捷键仅支持 Windows，请使用窗口按钮"
        # 先注册新增组合。失败时撤销新增项，原有快捷键保持有效，也允许互换。
        pending = {}
        for name, key in zip(names, keys):
            if key in self._registered:
                continue
            used = set(self._registered.values()) | set(pending.values())
            # 全部换键时，旧、新两组注册会短暂共存。
            ident = next(i for i in range(0x4310, 0x4310 + 2 * len(keys)) if i not in used)
            if not self._api.RegisterHotKey(None, ident, key[0] | MOD_NOREPEAT, key[1]):
                error = ctypes.get_last_error()
                for value in pending.values():
                    self._api.UnregisterHotKey(None, value)
                return f"无法注册 {name}，可能已被占用或由系统保留（错误 {error}）"
            pending[key] = ident
        if not self._registered:
            QCoreApplication.instance().installNativeEventFilter(self)
        for key in set(self._registered) - set(keys):
            self._api.UnregisterHotKey(None, self._registered.pop(key))
        self._registered.update(pending)
        self._bindings = {self._registered[k]: action for k, action in zip(keys, self.actions)}
        return ""

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and (action := self._bindings.get(msg.wParam)):
                action()
                return True, 0
        return False, 0

    def close(self):
        if self._registered:
            if app := QCoreApplication.instance():
                app.removeNativeEventFilter(self)
            for ident in self._registered.values():
                self._api.UnregisterHotKey(None, ident)
            self._registered.clear()
            self._bindings.clear()
