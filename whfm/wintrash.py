"""Windows only: move a file into the recycle bin through the Shell, so that it can be restored from there.

Where the recycle bin would not keep a file, Windows deletes it for good instead, and with FOF_NOCONFIRMATION it does
so without asking: on a drive without a recycle bin (a network share, for example), when the bin is switched off for
the drive, or when the file is larger than the bin. So the bin's settings are read first and such files are refused.
"""
import ctypes
import os

try:
    import ctypes.wintypes as wt
    import winreg
    shell32, kernel32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("kernel32")
except (AttributeError, ImportError, OSError, ValueError):  # not Windows
    shell32 = kernel32 = None

FO_DELETE = 3
FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x0004, 0x0010, 0x0040, 0x0400
DRIVE_FIXED = 3
# Per user and drive, written by the recycle bin's properties: NukeOnDelete 1 is "don't move files to the recycle bin",
# MaxCapacity the size in MB. The policies apply on top, from HKCU or HKLM.
BIT_BUCKET = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
POLICIES = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"

if shell32:
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR), ("pTo", wt.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wt.LPCWSTR)]

    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    kernel32.GetDiskFreeSpaceExW.argtypes = [wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulonglong), ctypes.c_void_p]


def registry_value(hive, key, name):
    """A value from the registry; None if the key or the value is missing. One that is there but cannot be read raises."""
    try:
        with winreg.OpenKey(hive, key) as opened:
            return winreg.QueryValueEx(opened, name)[0]
    except FileNotFoundError:
        return None


def bin_settings(path):
    """The recycle bin of the drive holding path as Windows applies it: {"volume", "off", "capacity" in bytes}; "off" and
    "capacity" are None when no settings are stored for the drive. None when the drive has no recycle bin WHFM can rely
    on, as a network drive."""
    mount, volume = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumePathNameW(str(path), mount, len(mount)) or kernel32.GetDriveTypeW(mount.value) != DRIVE_FIXED \
            or not kernel32.GetVolumeNameForVolumeMountPointW(mount.value, volume, len(volume)):
        return None
    guid = volume.value.rstrip("\\").rpartition("Volume")[2]  # \\?\Volume{...}\
    try:
        return stored_settings(mount.value, guid)
    except (OSError, TypeError):  # a value or policy that cannot be read could be the one that switches the bin off
        return {"volume": guid, "off": None, "capacity": None}


def stored_settings(mount, guid):
    key = BIT_BUCKET + "\\" + guid
    capacity = registry_value(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    if capacity is None:
        return {"volume": guid, "off": None, "capacity": None}
    hives = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)
    off = bool(registry_value(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete")) or \
        any(registry_value(hive, POLICIES, "NoRecycleFiles") for hive in hives)
    capacity *= 1024 * 1024
    for percent in (registry_value(hive, POLICIES, "RecycleBinSize") for hive in hives):
        if percent is not None:  # the policy sets the size in percent of the drive; the smaller size counts
            total = ctypes.c_ulonglong()
            if not kernel32.GetDiskFreeSpaceExW(mount, None, ctypes.byref(total), None):
                return None
            capacity = min(capacity, total.value * percent // 100)
    return {"volume": guid, "off": off, "capacity": capacity}


def refusal(paths):
    """Why the recycle bin would not keep these files, or None: "no_bin", "no_settings", "off" or "too_big". Together they must fit into
    their drive's bin, so that it does not make room for the last of them by dropping the first."""
    if not shell32:
        return "no_bin"
    sizes, capacities = {}, {}
    for path in paths:
        settings = bin_settings(path)
        if settings is None:
            return "no_bin"
        if settings["capacity"] is None:
            return "no_settings"
        if settings["off"]:
            return "off"
        volume = settings["volume"]
        sizes[volume] = sizes.get(volume, 0) + os.path.getsize(path)
        capacities[volume] = settings["capacity"]
    return "too_big" if any(size >= capacities[volume] for volume, size in sizes.items()) else None


def to_trash(path):
    """Moves one file into the recycle bin, without asking and without a progress window (WHFM asked before). An OSError
    carries the Shell's result as errno: 32 when another program has the file open."""
    reason = refusal([path])
    if reason:
        raise OSError(f"the recycle bin would not keep {path}: {reason}")
    operation = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=str(path) + "\0",  # the list of paths ends with a second null
                                fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI)
    result = shell32.SHFileOperationW(ctypes.byref(operation))
    if result or operation.fAnyOperationsAborted:
        raise OSError(result, f"could not move {path} to the recycle bin")
