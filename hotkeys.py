"""Global shortcuts that Windows consumes before the focused window sees them.

RegisterHotKey takes the combo, so a page's JavaScript never gets a keydown
for it. Whatever shortcut you set in cheeT1 stays off the page.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes
from typing import Callable

_log = logging.getLogger("pagemind.hotkeys")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

_LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
user32.DefWindowProcW.restype = _LRESULT
user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.RegisterClassW.restype = wintypes.ATOM
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_HOTKEY = 0x0312
HWND_MESSAGE = wintypes.HWND(-3)
CLASS_NAME = "SyncHostHotkey"

WNDPROC = ctypes.WINFUNCTYPE(
    _LRESULT,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HICON),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_VK = {
    "space": 0x20,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "enter": 0x0D,
    "return": 0x0D,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "page_up": 0x21,
    "pagedown": 0x22,
    "page_down": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    "print": 0x2C,
    "printscreen": 0x2C,
    "snapshot": 0x2C,
    "+": 0xBB,
    "=": 0xBB,
    "-": 0xBD,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
    ";": 0xBA,
}

_class_atom = 0
_wndproc_ref = None
_instances: dict[int, "StrictHotKeys"] = {}


def _to_vk(token: str) -> int | None:
    text = token.strip().lower().strip("<>")
    if not text:
        return None
    if len(text) == 1 and text.isalpha():
        return ord(text.upper())
    if len(text) == 1 and text.isdigit():
        return ord(text)
    if text.startswith("f") and text[1:].isdigit():
        number = int(text[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1
    if text in _VK:
        return _VK[text]
    if len(text) == 1:
        return _VK.get(text)
    return None


def _parse(spec: str) -> tuple[int, int] | None:
    mods = 0
    vk = None
    for raw in (spec or "").split("+"):
        token = raw.strip().lower().strip("<>")
        if not token:
            continue
        if token in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif token in ("alt", "option"):
            mods |= MOD_ALT
        elif token == "shift":
            mods |= MOD_SHIFT
        elif token in ("cmd", "win", "windows", "super"):
            mods |= MOD_WIN
        else:
            vk = _to_vk(token)
    if not mods or not vk:
        return None
    return mods | MOD_NOREPEAT, vk


@WNDPROC
def _wndproc(hwnd, message, wparam, lparam):
    host = _instances.get(int(hwnd))
    if message == WM_HOTKEY and host is not None:
        callback = host._callbacks.get(int(wparam))
        if callback is not None:
            try:
                callback()
            except Exception:
                _log.exception("Hotkey callback failed")
        return 0
    if message == WM_CLOSE:
        user32.DestroyWindow(hwnd)
        return 0
    if message == WM_DESTROY and host is not None:
        host._unregister()
        _instances.pop(int(hwnd), None)
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, message, wparam, lparam)


def _register_class(instance: int) -> None:
    global _class_atom, _wndproc_ref
    if _class_atom:
        return
    _wndproc_ref = _wndproc
    cls = WNDCLASSW()
    cls.lpfnWndProc = _wndproc_ref
    cls.hInstance = instance
    cls.lpszClassName = CLASS_NAME
    atom = user32.RegisterClassW(ctypes.byref(cls))
    if not atom:
        err = kernel32.GetLastError()
        if err not in (0, 1410):
            raise ctypes.WinError(err)
    _class_atom = atom or 1


class StrictHotKeys:
    """Listen for the configured combos. Each one is taken by Windows."""

    def __init__(self, hotkeys: dict[str, Callable], **kwargs):
        del kwargs
        self._specs = [(spec, callback) for spec, callback in hotkeys.items()]
        self._callbacks: dict[int, Callable] = {}
        self._hwnd = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._ok = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, name="cheet1-hotkeys", daemon=True)
        self._thread.start()
        if not self._ready.wait(3) or not self._ok:
            raise TimeoutError("Hotkey listener did not start")

    def stop(self) -> None:
        self._stop.set()
        hwnd = self._hwnd
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2)

    def join(self) -> None:
        thread = self._thread
        if thread:
            thread.join()

    def __enter__(self) -> "StrictHotKeys":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def _unregister(self) -> None:
        hwnd = self._hwnd
        for hot_id in list(self._callbacks):
            if hwnd:
                user32.UnregisterHotKey(hwnd, hot_id)
        self._callbacks.clear()
        self._hwnd = 0

    def _loop(self) -> None:
        try:
            instance = kernel32.GetModuleHandleW(None)
            _register_class(instance)
            hwnd = user32.CreateWindowExW(
                0,
                CLASS_NAME,
                "Sync Host",
                0,
                0,
                0,
                0,
                0,
                HWND_MESSAGE,
                None,
                instance,
                None,
            )
            if not hwnd:
                raise ctypes.WinError()
            self._hwnd = hwnd
            _instances[int(hwnd)] = self
            for index, (spec, callback) in enumerate(self._specs, start=1):
                parsed = _parse(spec)
                if not parsed:
                    _log.warning("Skipped shortcut %s", spec)
                    continue
                mods, vk = parsed
                if not user32.RegisterHotKey(hwnd, index, mods, vk):
                    _log.warning("Could not register %s (error %s)", spec, kernel32.GetLastError())
                    continue
                self._callbacks[index] = callback
                _log.info("Registered shortcut %s", spec)
            self._ok = True
            self._ready.set()
            if self._stop.is_set():
                user32.DestroyWindow(hwnd)
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            _log.exception("Hotkey listener failed")
            self._ready.set()
        finally:
            self._ready.set()
