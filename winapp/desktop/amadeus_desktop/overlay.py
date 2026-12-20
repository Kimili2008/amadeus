"""Win32 native click-through screen dim / CRT-off layered overlay (never steals focus or clicks)."""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes
from typing import Any

_GWL_EXSTYLE = -20
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000

_LWA_ALPHA = 0x00000002
_SW_HIDE = 0
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040

_WM_NCHITTEST = 0x0084
_WM_DESTROY = 0x0002
_HTTRANSPARENT = -1
_PM_REMOVE = 0x0001
_BLACK_BRUSH = 4

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


def _get_window_long_ptr(user32: Any, hwnd: int, index: int) -> int:
    fn = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    fn.argtypes = [wintypes.HWND, ctypes.c_int]
    fn.restype = ctypes.c_ssize_t
    return int(fn(hwnd, index))


def _set_window_long_ptr(user32: Any, hwnd: int, index: int, value: int) -> int:
    fn = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    fn.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    fn.restype = ctypes.c_ssize_t
    return int(fn(hwnd, index, value))


class DimOverlay:
    """Thread-safe translucent click-through overlay across the virtual desktop."""

    def __init__(self) -> None:
        self._q: queue.Queue[tuple[str, float]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.hwnd: int = 0
        self.level: float = 0.0
        self.crt: bool = False

    def start(self) -> None:
        if self._thread is not None or sys.platform != "win32":
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_win32, name="amadeus-dim-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def dim(self, level: float) -> None:
        clamped = max(0.0, min(0.85, float(level)))
        self.level = clamped
        self.crt = False
        self.start()
        self._q.put(("dim", clamped))

    def crt_off(self) -> None:
        self.level = 0.92
        self.crt = True
        self.start()
        self._q.put(("dim", 0.92))

    def clear(self) -> None:
        self.level = 0.0
        self.crt = False
        self._q.put(("clear", 0.0))

    def stop(self) -> None:
        self._q.put(("quit", 0.0))

    def _run_win32(self) -> None:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]

        wndproc_t = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        gdi32.GetStockObject.argtypes = [ctypes.c_int]
        gdi32.GetStockObject.restype = wintypes.HGDIOBJ

        def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_NCHITTEST:
                return _HTTRANSPARENT
            if msg == _WM_DESTROY:
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wndproc_cb = wndproc_t(wndproc)  # keep alive for lifetime of thread

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", wndproc_t),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HICON),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"AmadeusDimOverlayClass_{threading.get_ident()}"
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.hbrBackground = gdi32.GetStockObject(_BLACK_BRUSH)
        wc.lpszClassName = cls_name

        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.RegisterClassExW(ctypes.byref(wc))

        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND

        vx = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
        vy = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
        vw = int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)) or int(user32.GetSystemMetrics(0))
        vh = int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)) or int(user32.GetSystemMetrics(1))

        ex_style = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        hwnd = int(
            user32.CreateWindowExW(
                ex_style,
                cls_name,
                "AmadeusDimOverlay",
                _WS_POPUP,
                vx,
                vy,
                vw,
                vh,
                None,
                None,
                hinst,
                None,
            )
            or 0
        )
        self.hwnd = hwnd
        self._ready.set()
        if not hwnd:
            return

        user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL

        msg = wintypes.MSG()
        hwnd_topmost = wintypes.HWND(-1)

        try:
            while True:
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_REMOVE):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))

                try:
                    op, val = self._q.get(timeout=0.05)
                except queue.Empty:
                    continue

                if op == "quit":
                    break
                if op == "clear" or val <= 0.0:
                    user32.ShowWindow(hwnd, _SW_HIDE)
                elif op == "dim":
                    vx = int(user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
                    vy = int(user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
                    vw = int(user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)) or int(user32.GetSystemMetrics(0))
                    vh = int(user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)) or int(user32.GetSystemMetrics(1))
                    alpha = max(1, min(255, int(round(val * 255))))
                    user32.SetLayeredWindowAttributes(hwnd, 0, alpha, _LWA_ALPHA)
                    user32.SetWindowPos(hwnd, hwnd_topmost, vx, vy, vw, vh, _SWP_NOACTIVATE | _SWP_SHOWWINDOW)
        finally:
            if hwnd:
                user32.DestroyWindow(hwnd)
                self.hwnd = 0
            user32.UnregisterClassW(cls_name, hinst)


def set_hwnd_click_through(hwnd: int, enabled: bool) -> bool:
    """Toggle Win32 WS_EX_TRANSPARENT on an existing window handle."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        style = _get_window_long_ptr(user32, hwnd, _GWL_EXSTYLE)
        if enabled:
            style |= _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            style &= ~_WS_EX_TRANSPARENT
        _set_window_long_ptr(user32, hwnd, _GWL_EXSTYLE, style)
        user32.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED | _SWP_NOACTIVATE,
        )
        return True
    except Exception:  # noqa: BLE001
        return False


def set_hwnd_on_top(hwnd: int, on_top: bool) -> bool:
    """Thread-safe Win32 HWND_TOPMOST / HWND_NOTOPMOST toggle."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        insert_after = wintypes.HWND(-1 if on_top else -2)
        return bool(
            user32.SetWindowPos(
                hwnd,
                insert_after,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
        )
    except Exception:  # noqa: BLE001
        return False


def bring_hwnd_to_front(hwnd: int) -> None:
    """Restore and bring a Win32 window to the foreground."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        sw_restore = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, sw_restore)
        user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass
