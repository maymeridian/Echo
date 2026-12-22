'''
src/echo_voice/priority.py
Author: maymeridian
Description: Runs a process below normal priority, so long work stays out of the way of
             games and other programs.
             - Used by a recording's job, by `echo-voice import` and by the pools of the tools.
             - Only Windows is changed; elsewhere the call does nothing.
'''

from __future__ import annotations

import sys

BELOW_NORMAL = 0x4000  # Windows' BELOW_NORMAL_PRIORITY_CLASS


def lower_priority() -> bool:
    """Put this process below normal priority on Windows. Returns whether it is now; a
    computer that refuses it still does the work, at normal priority."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    # The types matter: a process handle is 64 bits wide, and passed as ctypes' default
    # 32-bit integer it is refused as invalid.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    return bool(kernel.SetPriorityClass(kernel.GetCurrentProcess(), BELOW_NORMAL))
