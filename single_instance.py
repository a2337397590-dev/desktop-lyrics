# -*- coding: utf-8 -*-
"""Named-mutex single-instance guard for the desktop lyrics/player.

Returns a keep-alive handle on success (first instance), or None if another
instance is already running (caller should exit immediately).
Keep the returned object referenced for the lifetime of the process.
"""
import ctypes
from ctypes import wintypes as w

ERROR_ALREADY_EXISTS = 183


def acquire(name):
    """Acquire a global named mutex. Return handle (keep ref!) or None."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = w.HANDLE
    kernel32.CreateMutexW.argtypes = [w.LPVOID, w.BOOL, w.LPCWSTR]
    h = kernel32.CreateMutexW(None, False, "Global\\" + name)
    if not h:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(h)
        return None
    return h
