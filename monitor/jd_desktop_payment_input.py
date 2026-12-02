"""Click a verified JD payment keypad key in its foreground native window."""
import ctypes
from ctypes import wintypes


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG), ("y", wintypes.LONG),
        ("mouse_data", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("extra_info", ctypes.c_size_t),
    ]


class InputData(ctypes.Union):
    _fields_ = [("mouse", MouseInput)]


class Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("data", InputData)]


def click_payment_key(reader, window, key):
    hwnd = window.CurrentNativeWindowHandle
    if not hwnd or key.CurrentIsOffscreen or not key.CurrentIsEnabled:
        return False
    api = reader.user32
    api.GetForegroundWindow.argtypes = ()
    api.GetForegroundWindow.restype = wintypes.HWND
    api.SetForegroundWindow.argtypes = (wintypes.HWND,)
    api.SetForegroundWindow.restype = wintypes.BOOL
    api.WindowFromPoint.argtypes = (wintypes.POINT,)
    api.WindowFromPoint.restype = wintypes.HWND
    api.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    api.GetAncestor.restype = wintypes.HWND
    api.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
    api.SendInput.restype = wintypes.UINT

    if api.GetForegroundWindow() != hwnd:
        api.SetForegroundWindow(hwnd)
    rect = key.CurrentBoundingRectangle
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return False
    x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    hit = api.WindowFromPoint(wintypes.POINT(x, y))
    if not hit or api.GetAncestor(hit, 2) != hwnd or api.GetForegroundWindow() != hwnd:
        return False
    left, top, width, height = (api.GetSystemMetrics(metric) for metric in (76, 77, 78, 79))
    if width < 2 or height < 2 or not (left <= x < left + width and top <= y < top + height):
        return False
    absolute_x = round((x - left) * 65535 / (width - 1))
    absolute_y = round((y - top) * 65535 / (height - 1))
    events = (Input * 3)()
    events[0].data.mouse = MouseInput(absolute_x, absolute_y, 0, 0xC001, 0, 0)
    events[1].data.mouse.flags = 0x0002
    events[2].data.mouse.flags = 0x0004
    return api.SendInput(len(events), events, ctypes.sizeof(Input)) == len(events)
