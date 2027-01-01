"""Pure-ctypes Win32 helpers: DPI awareness, Roblox window rect, SendInput, hotkeys.

Zero external dependencies. Uses hardware scan codes for keyboard input so Roblox
reliably registers UI Navigation and key presses.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
from typing import Optional, Tuple

user32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    _winmm = ctypes.WinDLL("winmm")
except Exception:
    _winmm = None


def begin_high_res_timer() -> None:
    """Request 1ms Windows timer resolution for smooth loop pacing on laptops."""
    if _winmm is not None:
        try:
            _winmm.timeBeginPeriod(1)
        except Exception:
            pass


def end_high_res_timer() -> None:
    """Release 1ms Windows timer resolution request."""
    if _winmm is not None:
        try:
            _winmm.timeEndPeriod(1)
        except Exception:
            pass

# DPI awareness constants
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

# SendInput constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VK_TO_VSC = 0

# Virtual key codes
VK_F1 = 0x70
VK_F2 = 0x71
VK_F3 = 0x72
VK_F4 = 0x73
VK_ESCAPE = 0x1B
VK_RETURN = 0x0D
VK_S = 0x53
VK_DOWN = 0x28
VK_OEM_5 = 0xDC  # '\' on US keyboard (default Roblox UI Navigation toggle)
VK_OEM_2 = 0xBF  # '/'
VK_OEM_1 = 0xBA  # ';'
VK_OEM_3 = 0xC0  # '`'

NAV_KEY_MAP = {
    "\\": VK_OEM_5,
    "/": VK_OEM_2,
    ";": VK_OEM_1,
    "`": VK_OEM_3,
}

# System metrics for virtual desktop coordinates
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CXSCREEN = 0
SM_CYSCREEN = 1

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_union", _INPUT_UNION),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness so pixel coords match screen capture."""
    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_primary_screen_size() -> Tuple[int, int]:
    return (
        int(user32.GetSystemMetrics(SM_CXSCREEN)),
        int(user32.GetSystemMetrics(SM_CYSCREEN)),
    )


def find_roblox_hwnd():
    """Handle of the Roblox player window, or None."""
    found_hwnd = None

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd, _lparam):
        nonlocal found_hwnd
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title == "Roblox":
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls_buf, 64)
            # Standard Roblox desktop client class is WINDOWSCLIENT (or UWP ApplicationFrameWindow)
            if cls_buf.value in ("WINDOWSCLIENT", "ApplicationFrameWindow", "Roblox"):
                found_hwnd = hwnd
                return False
            if found_hwnd is None:
                found_hwnd = hwnd
        return True

    user32.EnumWindows(_enum_cb, 0)
    return found_hwnd


def find_roblox_client_rect() -> Optional[Tuple[int, int, int, int]]:
    """Find Roblox client area in screen coordinates: (left, top, width, height)."""
    found_hwnd = find_roblox_hwnd()
    if not found_hwnd:
        return None

    rect = RECT()
    if not user32.GetClientRect(found_hwnd, ctypes.byref(rect)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width < 200 or height < 150:
        return None

    pt = POINT(0, 0)
    if not user32.ClientToScreen(found_hwnd, ctypes.byref(pt)):
        return None
    return (int(pt.x), int(pt.y), int(width), int(height))


def get_cursor_pos() -> Tuple[int, int]:
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def move_cursor(x: int, y: int) -> None:
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    abs_x = int(((x - vx) * 65535) / max(1, vw - 1))
    abs_y = int(((y - vy) * 65535) / max(1, vh - 1))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, abs_x, abs_y)


def ensure_roblox_cast_ready(roblox_rect: Optional[Tuple[int, int, int, int]]) -> None:
    """Ensure Roblox is focused and cursor is in a safe viewport spot before casting."""
    if roblox_rect is None:
        return
    rx, ry, rw, rh = roblox_rect
    cx, cy = get_cursor_pos()

    def _point_is_roblox(px: int, py: int) -> bool:
        hwnd = user32.WindowFromPoint(POINT(px, py))
        if not hwnd:
            return False
        root = user32.GetAncestor(hwnd, 2)  # GA_ROOT = 2
        target = root or hwnd
        length = user32.GetWindowTextLengthW(target)
        if length == 0:
            return False
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(target, buf, length + 1)
        return buf.value.strip() == "Roblox"

    # Check that cursor isn't hovering over Chat (left), Leaderboard (right),
    # Topbar (top), or Hotbar/Backpack (bottom) inside Roblox — otherwise a cast
    # click gets swallowed by Roblox HUD instead of casting the rod!
    in_safe_center = (
        (rx + int(rw * 0.22)) <= cx <= (rx + int(rw * 0.78))
        and (ry + int(rh * 0.16)) <= cy <= (ry + int(rh * 0.66))
    )

    # If Roblox is already focused and cursor is already safely inside center viewport, don't move it
    if is_roblox_foreground() and in_safe_center and _point_is_roblox(cx, cy):
        return

    # Find a point on Roblox center viewport not covered by Auto-FISCH always-on-top window
    candidates = [
        (rx + int(rw * 0.50), ry + int(rh * 0.36)),
        (rx + int(rw * 0.34), ry + int(rh * 0.36)),
        (rx + int(rw * 0.66), ry + int(rh * 0.36)),
        (rx + int(rw * 0.50), ry + int(rh * 0.52)),
        (rx + int(rw * 0.34), ry + int(rh * 0.52)),
        (rx + int(rw * 0.66), ry + int(rh * 0.52)),
    ] + [(rx + int(rw * fx), ry + int(rh * fy)) for fy in (0.19, 0.63, 0.40) for fx in (0.76, 0.24, 0.50)]
    safe_x, safe_y = candidates[0]
    for px, py in candidates:
        if _point_is_roblox(px, py):
            safe_x, safe_y = px, py
            break

    move_cursor(safe_x, safe_y)
    time.sleep(0.020)
    if not is_roblox_foreground():
        time.sleep(0.025)
        mouse_down()
        time.sleep(0.020)
        mouse_up()
        time.sleep(0.20)


def is_roblox_foreground() -> bool:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    length = user32.GetWindowTextLengthW(hwnd)
    if length == 0:
        return False
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip() == "Roblox"


def _send_mouse(flags: int, dx: int = 0, dy: int = 0) -> None:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def mouse_down() -> None:
    # [FischMacro patch] Roblox sometimes ignores a press until the cursor has moved;
    # a net-zero 1px nudge makes every press register.
    _send_mouse(MOUSEEVENTF_MOVE, 1, 0)
    _send_mouse(MOUSEEVENTF_MOVE, -1, 0)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)


def mouse_up() -> None:
    _send_mouse(MOUSEEVENTF_LEFTUP)


def right_down() -> None:
    _send_mouse(MOUSEEVENTF_MOVE, 1, 0)
    _send_mouse(MOUSEEVENTF_MOVE, -1, 0)
    _send_mouse(MOUSEEVENTF_RIGHTDOWN)


def right_up() -> None:
    _send_mouse(MOUSEEVENTF_RIGHTUP)


def is_lmb_physically_down() -> bool:
    """Return True if Windows currently reports Left Mouse Button as held down."""
    return bool(user32.GetAsyncKeyState(0x01) & 0x8000)


def move_and_click(x: int, y: int, hold_sec: float = 0.025) -> None:
    """Move cursor to absolute screen pixel (x, y) and perform a left click."""
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))

    abs_x = int(((x - vx) * 65535) / max(1, vw - 1))
    abs_y = int(((y - vy) * 65535) / max(1, vh - 1))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, abs_x, abs_y)
    # Small relative nudge so Roblox registers cursor hover over UI buttons
    _send_mouse(MOUSEEVENTF_MOVE, 1, 0)
    time.sleep(0.01)
    mouse_down()
    time.sleep(hold_sec)
    mouse_up()


def key_tap(vk_code: int, hold_sec: float = 0.025) -> None:
    """Tap a keyboard key using hardware scan code (compatible with Roblox)."""
    scan = int(user32.MapVirtualKeyW(vk_code, MAPVK_VK_TO_VSC))
    if scan == 0:
        return

    down = INPUT()
    down.type = INPUT_KEYBOARD
    down.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=KEYEVENTF_SCANCODE, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))

    time.sleep(hold_sec)

    up = INPUT()
    up.type = INPUT_KEYBOARD
    up.ki = KEYBDINPUT(
        wVk=0,
        wScan=scan,
        dwFlags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP,
        time=0,
        dwExtraInfo=0,
    )
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


class HotkeyPoller:
    """Global hotkeys via GetAsyncKeyState, sampled on its own fast thread so a quick tap is
    never missed even when the UI refreshes slowly (low-end mode)."""

    def __init__(self, vk_codes: Tuple[int, ...]) -> None:
        import threading
        for vk in vk_codes:
            user32.GetAsyncKeyState(vk)            # forget presses from before the app was opened
        self._prev = {vk: False for vk in vk_codes}
        self._hits: list[int] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def set_keys(self, vk_codes: Tuple[int, ...]) -> None:
        for vk in vk_codes:
            user32.GetAsyncKeyState(vk)
        with self._lock:
            self._prev = {vk: True for vk in vk_codes}       # one that is still held doesn't count yet
            self._hits = []

    def _run(self) -> None:
        import time as _t
        while True:
            prev = self._prev                     # set_keys puts a new one in its place
            for vk, was_down in list(prev.items()):
                st = user32.GetAsyncKeyState(vk)
                is_down = bool(st & 0x8000)
                if (is_down and not was_down) or (st & 0x0001 and not is_down and not was_down):
                    with self._lock:
                        self._hits.append(vk)
                prev[vk] = is_down
            _t.sleep(0.012)

    def poll(self) -> list[int]:
        with self._lock:
            triggered, self._hits = self._hits, []
        return triggered


def setup_report():
    """Checks that decide whether the macro can see the game on this PC.
    Returns a list of (status, text) with status 'ok', 'warn' or 'bad'."""
    out = []
    hwnd = find_roblox_hwnd()
    if not hwnd:
        return [("bad", "Roblox isn't open (open Fisch in the Roblox app, not the browser)")]
    if user32.IsIconic(hwnd):
        out.append(("bad", "Roblox is minimized - restore it"))
        return out
    rect = find_roblox_client_rect()
    if rect is None:
        out.append(("bad", "Roblox window is too small to read"))
        return out
    x, y, w, h = rect
    if w < 1100 or h < 620:
        out.append(("warn", f"Roblox is small ({w}x{h}) - make it bigger, 1280x720 or more works best"))
    else:
        out.append(("ok", f"Roblox found: {w}x{h}"))
    try:
        dpi = int(user32.GetDpiForWindow(hwnd)) or 96
        pct = round(dpi * 100 / 96)
        out.append(("ok", f"Display scale {pct}% (any scale works)"))
    except Exception:
        pass
    try:
        mon = user32.MonitorFromWindow(hwnd, 2)
        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                        ("dwFlags", wintypes.DWORD)]
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            mw = mi.rcMonitor.right - mi.rcMonitor.left
            mh = mi.rcMonitor.bottom - mi.rcMonitor.top
            full = w >= mw - 2 and h >= mh - 2
            out.append(("ok", "Fullscreen" if full else f"Windowed on a {mw}x{mh} screen"))
            m = mi.rcMonitor                          # 16 px slack: maximized windows overhang a little
            if x < m.left - 16 or y < m.top - 16 or x + w > m.right + 16 or y + h > m.bottom + 16:
                out.append(("warn", "Part of Roblox is off-screen - move it fully onto one screen"))
    except Exception:
        pass
    try:
        import mss
        import numpy as np
        with mss.mss() as sct:
            img = np.asarray(sct.grab({"left": x, "top": y, "width": w, "height": h}))[:, :, :3]
        m = float(img.mean())
        if m < 3:
            out.append(("bad", "Screen capture is black - turn off HDR, or move Roblox to your main screen"))
        else:
            out.append(("ok", "Screen capture works"))
    except Exception as e:
        out.append(("bad", f"Screen capture failed: {e}"))
    out.append(("ok" if is_roblox_foreground() else "warn",
                "Roblox is focused" if is_roblox_foreground()
                else "Roblox isn't focused right now (Start focuses it for you)"))
    return out


# ---- camera / graphics prep (plain input, same as a player would do) -------------------------
MOUSEEVENTF_WHEEL = 0x0800


def mouse_wheel(notches: int) -> None:
    """Scroll the wheel: positive = up (zoom in), negative = down."""
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx=0, dy=0, mouseData=ctypes.c_uint32(120 * int(notches)).value,
                        dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _key_event(vk_code: int, up: bool) -> None:
    scan = int(user32.MapVirtualKeyW(vk_code, MAPVK_VK_TO_VSC))
    if scan == 0:
        return
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(wVk=0, wScan=scan,
                        dwFlags=KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0),
                        time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def lower_roblox_graphics(steps: int = 10, stopped=lambda: False) -> None:
    """Shift+F10 lowers Roblox's graphics quality one step (manual graphics mode)."""
    VK_SHIFT, VK_F10 = 0x10, 0x79
    _key_event(VK_SHIFT, False)
    time.sleep(0.03)
    try:
        for _ in range(steps):
            if stopped():
                break
            key_tap(VK_F10, hold_sec=0.02)
            time.sleep(0.05)
    finally:
        _key_event(VK_SHIFT, True)


def zoom_camera_in(back_out: int = 2, stopped=lambda: False) -> None:
    """Zoom all the way in (first person stops at the limit), then a few notches back out."""
    for _ in range(25):
        if stopped():
            return
        mouse_wheel(1)
        time.sleep(0.02)
    time.sleep(0.15)
    for _ in range(max(0, back_out)):
        mouse_wheel(-1)
        time.sleep(0.05)
