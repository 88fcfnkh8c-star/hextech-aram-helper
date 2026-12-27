"""只读查询英雄联盟窗口、按键和光标，不注册钩子或改变窗口状态。"""

import ctypes
import os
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


_GA_ROOTOWNER = 3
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
        api.EnumWindows.restype = wintypes.BOOL
        api.GetForegroundWindow.argtypes = []
        api.GetForegroundWindow.restype = wintypes.HWND
        api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        api.GetAncestor.restype = wintypes.HWND
        api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, wintypes.LPDWORD]
        api.GetWindowThreadProcessId.restype = wintypes.DWORD
        for function in (api.IsWindowVisible, api.IsIconic):
            function.argtypes = [wintypes.HWND]
            function.restype = wintypes.BOOL
        for function in (api.GetClassNameW, api.GetWindowTextW):
            function.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            function.restype = ctypes.c_int
        api.GetClientRect.argtypes = [wintypes.HWND, wintypes.LPRECT]
        api.GetClientRect.restype = wintypes.BOOL
        api.ClientToScreen.argtypes = [wintypes.HWND, wintypes.LPPOINT]
        api.ClientToScreen.restype = wintypes.BOOL
        api.GetAsyncKeyState.argtypes = [ctypes.c_int]
        api.GetAsyncKeyState.restype = wintypes.SHORT
        api.GetCursorPos.argtypes = [wintypes.LPPOINT]
        api.GetCursorPos.restype = wintypes.BOOL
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


def _usable_game_rect(rect: WindowRect) -> bool:
    return rect.width >= 320 and rect.height >= 180


def _find_window(api, *, game: bool, kernel32=None) -> tuple[int, WindowRect, bool] | None:
    kernel = _kernel32() if kernel32 is None else kernel32
    if api is None or kernel is None:
        return None
    name = ctypes.create_unicode_buffer(256)
    title = ctypes.create_unicode_buffer(512)

    def process_id(hwnd):
        pid = wintypes.DWORD()
        return pid.value if api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) else 0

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
        pid = process_id(hwnd)
        if not pid:
            return None
        image = _process_image(kernel, pid)
        names = {"league of legends.exe"} if game else _CLIENT_NAMES
        if not image or image.name.casefold() not in names:
            return None
        rect = _client_rect(api, hwnd)
        if not rect or (game and not _usable_game_rect(rect)):
            return None
        return rect, pid

    try:
        # 前台轮询最常见，命中后无需枚举其余应用。标题允许含版本号等附加信息。
        foreground = api.GetForegroundWindow()
        get_ancestor = getattr(api, "GetAncestor", None)
        if game and foreground and get_ancestor:
            # 附属窗也可能沿用游戏标题。优先取实际游戏主窗的客户区。
            root = get_ancestor(foreground, _GA_ROOTOWNER)
            if isinstance(root, int) and root and root != foreground:
                owner = match(root)
                if owner:
                    return root, owner[0], True
        if foreground and (direct := match(foreground)):
            return foreground, direct[0], True
        foreground_pid = process_id(foreground) if game and foreground else 0
        result = None

        @_EnumProc
        def visit(hwnd, _):
            nonlocal result
            try:
                if hwnd != foreground and (candidate := match(hwnd)):
                    rect, pid = candidate
                    # 无属主的同进程输入窗也可能持有前台。不同实例不能互相借用前台状态。
                    active = game and pid == foreground_pid
                    if result is None or active:
                        result = hwnd, rect, active
                    return bool(foreground_pid and not active)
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


def is_usable_game_window(window: tuple[int, WindowRect, bool] | None) -> bool:
    """切屏恢复时客户区可能短暂缩成标题栏大小，此时不扫描或显示提示。"""
    if not window:
        return False
    hwnd, rect, _ = window
    return bool(type(hwnd) is int and hwnd > 0 and rect and _usable_game_rect(rect))


def is_game_foreground(window: tuple[int, WindowRect, bool] | None) -> bool:
    return is_usable_game_window(window) and bool(window[2])


def is_assistant_foreground(user32=None) -> bool:
    """原生托盘菜单等前台窗口未必有对应的 Qt 焦点窗口。"""
    api = _user32() if user32 is None else user32
    try:
        hwnd = api.GetForegroundWindow() if api is not None else None
        pid = wintypes.DWORD()
        return bool(hwnd and api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    and pid.value == os.getpid())
    except OSError:
        return False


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
