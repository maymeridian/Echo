'''
tests/test_priority.py
Author: maymeridian
Description: Long work runs below normal priority (Windows only).
'''

from __future__ import annotations

import subprocess
import sys

import pytest

from echo_voice.priority import BELOW_NORMAL

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' priority classes")

# Lowers its own priority, then asks Windows what it is.
CHECK = """
import ctypes
from ctypes import wintypes
from echo_voice.priority import lower_priority
print(lower_priority())
kernel = ctypes.WinDLL("kernel32")
kernel.GetCurrentProcess.restype = wintypes.HANDLE
kernel.GetPriorityClass.argtypes = (wintypes.HANDLE,)
print(kernel.GetPriorityClass(kernel.GetCurrentProcess()))
"""


def test_a_process_can_lower_its_priority():
    """A process of its own, started at normal priority, ends below it."""
    done = subprocess.run(
        [sys.executable, "-c", CHECK],
        capture_output=True,
        text=True,
        check=True,
        creationflags=subprocess.NORMAL_PRIORITY_CLASS,
    )
    assert done.stdout.split() == ["True", str(BELOW_NORMAL)]
