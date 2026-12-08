# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Live NT-volume final paths, with the original DOS-volume API as fallback."""
from _thread import allocate_lock
import ntpath
import sys


_original = getattr(ntpath, "_getfinalpathname", None)
_lock = allocate_lock()
_api = None
_buffers = None
_buffer_type = None
_invalid_handle = None
_dos_maps = ({}, {})


def check_runtime():
    if sys.platform != "win32" or sys.implementation.name != "cpython" or sys.version_info[:3] not in ((3, 12, 10), (3, 13, 17), (3, 14, 10), (3, 15, 2)):
        raise ValueError("NT final paths require Windows CPython 3.12.10, 3.13.17, 3.14.10 or 3.15.2")


def _build_dos_map(api, buffer_type):
    exact, folded = {}, {}
    buffer = buffer_type()
    drives = api.GetLogicalDrives()
    for index in range(26):
        if drives & (1 << index):
            drive = chr(65 + index) + ":"
            if not api.QueryDosDeviceW(drive, buffer, len(buffer)):
                continue
            device = buffer.value
            # SUBST and network mappings are not volume roots. Ambiguous aliases use DOS.
            if not device.casefold().startswith("\\device\\") or "\\" in device[8:]:
                continue
            key = device.casefold()
            folded[key] = None if key in folded else "\\\\?\\" + drive
            exact[device] = folded[key]
    exact = {device: folded[device.casefold()] for device in exact if folded[device.casefold()] is not None}
    return exact, {key: value for key, value in folded.items() if value is not None}


def _initialize():
    global _api, _buffers, _buffer_type, _invalid_handle, _dos_maps
    with _lock:
        if _api is not None:
            return
        import ctypes
        from ctypes import wintypes
        from threading import local

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        api.CreateFileW.restype = wintypes.HANDLE
        api.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
        api.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        api.QueryDosDeviceW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        api.QueryDosDeviceW.restype = wintypes.DWORD
        api.GetLogicalDrives.argtypes = ()
        api.GetLogicalDrives.restype = wintypes.DWORD
        _buffer_type = ctypes.c_wchar * 1024
        _invalid_handle = ctypes.c_void_p(-1).value
        _buffers = local()
        _dos_maps = _build_dos_map(api, _buffer_type)
        _api = api


def _nt_getfinalpathname(path):
    global _dos_maps
    if not isinstance(path, str) or not path or "\x00" in path:
        return _original(path)
    if _api is None:
        # ctypes imports sysconfig, which resolves sys.executable on Python 3.13.
        module = sys.modules.get("ctypes")
        if getattr(getattr(module, "__spec__", None), "_initializing", False):
            return _original(path)
        _initialize()
    buffer = getattr(_buffers, "value", None)
    if buffer is None:
        buffer = _buffers.value = _buffer_type()
    handle = _api.CreateFileW(path, 0, 7, None, 3, 0x02000000, None)
    if handle == _invalid_handle or handle is None:
        return _original(path)
    try:
        length = _api.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0x2)
        final = buffer.value if 0 < length < len(buffer) else ""
    finally:
        _api.CloseHandle(handle)
    if final.startswith("\\Device\\"):
        split = final.find("\\", 8)
        if split != -1:
            device, suffix = final[:split], final[split:]
            exact, folded = _dos_maps
            drive = exact.get(device) or folded.get(device.casefold())
            if drive is None:
                with _lock:
                    _dos_maps = _build_dos_map(_api, _buffer_type)
                    exact, folded = _dos_maps
                drive = exact.get(device) or folded.get(device.casefold())
            if drive is not None:
                return drive + suffix
    return _original(path)


def activate():
    check_runtime()
    if ntpath._getfinalpathname is _nt_getfinalpathname:
        return
    if ntpath._getfinalpathname is not _original:
        raise RuntimeError("NT final-path activation found a modified original implementation")
    ntpath._getfinalpathname = _nt_getfinalpathname
