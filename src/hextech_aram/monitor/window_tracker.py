"""只读查询英雄联盟窗口、按键和光标，不注册钩子或改变窗口状态。"""

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache

from ..config import peek_key_code as peek_key_code
from .lcu_client import _CLIENT_NAMES, _kernel32, _process_image


@dataclass(frozen=True, slots=True)
class WindowRect:
    """客户区在虚拟桌面上的物理像素矩形。副屏的起点允许为负数。"""

    left: int
    top: int
    width: int
    height: int


_EnumProc = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM,
)


@cache
def _user32():
    if sys.platform != "win32":
        return None
    try:
        api = ctypes.WinDLL("user32")
        # 显式声明 HWND 与回调签名，避免在 64 位系统上按 int 截断句柄。
        api.EnumWindows.argtypes = [_EnumProc, wintypes.LPARAM]
        api.GetForegroundWindow.argtypes = []
        api.GetForegroundWindow.restype = wintypes.HWND
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, wintypes.LPDWORD]
        api.GetWindowThreadProcessId.restype = wintypes.DWORD
        for function in (api.IsWindowVisible, api.IsIconic):
            function.argtypes = [wintypes.HWND]
        for function in (api.GetClassNameW, api.GetWindowTextW):
            function.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        api.GetClientRect.argtypes = [wintypes.HWND, wintypes.LPRECT]
        api.ClientToScreen.argtypes = [wintypes.HWND, wintypes.LPPOINT]
        api.GetAsyncKeyState.argtypes = [ctypes.c_int]
        api.GetAsyncKeyState.restype = wintypes.SHORT
        api.GetCursorPos.argtypes = [wintypes.LPPOINT]
        return api
    except (AttributeError, OSError):
        return None


def _client_rect(api, hwnd: int) -> WindowRect | None:
    # Qt 主程序已按显示器感知 DPI。直接取客户区，勿叠加 Qt 缩放系数或标题栏高度。
    rect = wintypes.RECT()
    if not api.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    origin = wintypes.POINT(rect.left, rect.top)
    if width <= 0 or height <= 0 or not api.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    return WindowRect(origin.x, origin.y, width, height)


def _find_window(api, *, game: bool, kernel32=None) -> tuple[int, WindowRect, bool] | None:
    kernel = _kernel32() if kernel32 is None else kernel32
    if api is None or kernel is None:
        return None
    name = ctypes.create_unicode_buffer(256)
    title = ctypes.create_unicode_buffer(512)

    def match(hwnd):
        if not api.IsWindowVisible(hwnd) or api.IsIconic(hwnd):
            return None
        window_class = name.value.casefold() if api.GetClassNameW(hwnd, name, len(name)) else ""
        if window_class == "riotwindowclass":
            if not game:
                return None
        else:
            caption = title.value.strip().casefold() if api.GetWindowTextW(hwnd, title, len(title)) else ""
            caption = caption.replace("™", " (tm)").replace("  ", " ")
            game_title = "league of legends (tm) client" in caption or "英雄联盟 (tm) 客户端" in caption
            if game_title != game:
                return None
            if not game and window_class != "rclient" and caption not in ("league of legends", "英雄联盟", "英雄联盟客户端"):
                return None
        # 标题和类名都只是预筛选。读不到进程映像时也不能允许自动截屏或吸附。
        pid = wintypes.DWORD()
        if not api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
            return None
        image = _process_image(kernel, pid.value)
        names = {"league of legends.exe"} if game else _CLIENT_NAMES
        if not image or image.name.casefold() not in names:
            return None
        return _client_rect(api, hwnd)

    try:
        # 前台轮询最常见，命中后无需枚举其余应用。标题允许含版本号等附加信息。
        foreground = api.GetForegroundWindow()
        if foreground and (rect := match(foreground)):
            return foreground, rect, True
        result = None

        @_EnumProc
        def visit(hwnd, _):
            nonlocal result
            try:
                if hwnd != foreground and (rect := match(hwnd)):
                    result = hwnd, rect, False
                    return False
            except OSError:
                pass  # 枚举过程中该窗口可能已销毁。
            return True

        api.EnumWindows(visit, 0)
        return result
    except OSError:
        return None


def find_lol_game_window(user32=None, kernel32=None) -> tuple[int, WindowRect, bool] | None:
    """返回局内游戏的窗口句柄、客户区屏幕矩形及是否位于前台。"""
    return _find_window(_user32() if user32 is None else user32, game=True, kernel32=kernel32)


def find_lol_client_window(user32=None, kernel32=None) -> tuple[int, WindowRect, bool] | None:
    """返回大厅或选人窗口，始终排除局内游戏。"""
    return _find_window(_user32() if user32 is None else user32, game=False, kernel32=kernel32)


def is_virtual_key_pressed(vk_code: int, user32=None) -> bool:
    """仅使用当前按下状态，忽略曾经按下的低位。"""
    if type(vk_code) is not int or not 1 <= vk_code <= 254:
        return False
    api = _user32() if user32 is None else user32
    try:
        return api is not None and api.GetAsyncKeyState(vk_code) & 0x8000 != 0
    except OSError:
        return False


def get_cursor_pos(user32=None) -> tuple[int, int] | None:
    """查询失败时返回空值，避免把不可用的光标当作左上角。"""
    api = _user32() if user32 is None else user32
    point = wintypes.POINT()
    try:
        if api is not None and api.GetCursorPos(ctypes.byref(point)):
            return point.x, point.y
    except OSError:
        pass
    return None
