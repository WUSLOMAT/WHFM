"""Windows only: bring the Explorer window that shows the file WHFM opened it for to the front.

WHFM runs as a background process, and Windows does not let such a process put a new window in front of the
browser: without help Explorer opens behind it (measured on 27.09.2026, nine windows behind Firefox). Joining the
input of the current foreground window for a moment allows it; a mouse move by 0/0 is the fallback.
Which window shows which folder only the Shell knows (tabs included); it is asked through PowerShell.
"""
import ctypes
import os
import subprocess
import time

try:
    import ctypes.wintypes as wt
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
except (AttributeError, OSError, ValueError):  # not Windows
    user32 = kernel32 = None

if user32:
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    for name in ("SetForegroundWindow", "BringWindowToTop", "IsIconic", "IsWindowVisible"):
        getattr(user32, name).argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
    ENUM_WINDOWS = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                    ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _Union(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("padding", ctypes.c_byte * 32)]
        _anonymous_ = ("u",)
        _fields_ = [("type", wt.DWORD), ("u", _Union)]


def explorer_windows():
    """Handles of the visible Explorer folder windows."""
    if not user32:
        return set()
    found = []

    def collect(hwnd, _):
        name = ctypes.create_unicode_buffer(32)
        user32.GetClassNameW(hwnd, name, 32)
        if name.value == "CabinetWClass" and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(ENUM_WINDOWS(collect), 0)
    return set(found)


def to_front(hwnd):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    theirs = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    ours = kernel32.GetCurrentThreadId()
    attached = bool(theirs) and theirs != ours and bool(user32.AttachThreadInput(ours, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(ours, theirs, False)
    if user32.GetForegroundWindow() != hwnd:
        move = INPUT(type=0)  # INPUT_MOUSE
        move.mi.dwFlags = 0x0001  # MOUSEEVENTF_MOVE by 0/0: counts as input, moves nothing
        user32.SendInput(1, ctypes.byref(move), ctypes.sizeof(INPUT))
        user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


SHOWING = ("foreach ($w in @((New-Object -ComObject Shell.Application).Windows())) "
           "{ try { if ($w.Document.Folder.Self.Path -ieq $env:WHFM_FOLDER) { [string]$w.HWND } } catch {} }")


def folder_windows(folder):
    """Handles of the Explorer windows that show this folder (a window with several tabs appears once per tab)."""
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SHOWING], capture_output=True,
                                text=True, timeout=15, env={**os.environ, "WHFM_FOLDER": str(folder)},
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    handles = []
    for line in result.stdout.split():
        try:
            handles.append(int(line) & 0xFFFFFFFF)  # COM gives a signed 32-bit number
        except ValueError:
            pass
    return handles


def pick(before, visible, showing, settled):
    """The window to bring forward: a new one that shows the folder. Only once no new window is still opening
    (settled), one that showed it before, which Explorer may have reused as a window or a tab; otherwise a new
    window whose folder the Shell does not know yet would lose against an old one. None while neither fits."""
    showing = [hwnd for hwnd in showing if hwnd in visible]
    fresh = [hwnd for hwnd in showing if hwnd not in before]
    if fresh:
        return fresh[0]
    return showing[0] if settled and showing else None


def front_folder_window(folder, before, timeout=6.0):
    """Waits until an Explorer window shows the folder of the file and brings exactly that window to the front."""
    if not user32:
        return False
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        time.sleep(0.4)  # Explorer opens the folder a moment after its window
        visible, waited = explorer_windows(), time.monotonic() - start
        new = visible - before
        # Settled: 1.5 s without a new window (Explorer may have reused one), or 3 s in any case.
        settled = (not new and waited > 1.5) or waited > 3.0
        if new or settled:
            hwnd = pick(before, visible, folder_windows(folder), settled)
            if hwnd:
                return to_front(hwnd)
    return False
