"""Peek at owned child exit status without freeing its PID before group cleanup.

Prefer Python's waitid. macOS only exposes it in Python 3.13+, so older 64-bit
Darwin runtimes bind the same public libSystem API using standard-library ctypes.
The siginfo_t layout follows the Darwin SDK's sys/signal.h; no polling/reaping
fallback, process inventory, extra thread or per-child descriptor is used.
"""

import ctypes
import errno
from functools import lru_cache
import os
import sys


WAIT_FIELDS = ('P_PID', 'WEXITED', 'WNOHANG', 'WNOWAIT', 'CLD_EXITED')


class _Sigval(ctypes.Union):
    _fields_ = [('integer', ctypes.c_int), ('pointer', ctypes.c_void_p)]


class _DarwinSiginfo(ctypes.Structure):
    _fields_ = [('signo', ctypes.c_int), ('error', ctypes.c_int),
                ('code', ctypes.c_int), ('pid', ctypes.c_int),
                ('uid', ctypes.c_uint), ('status', ctypes.c_int),
                ('address', ctypes.c_void_p), ('value', _Sigval),
                ('band', ctypes.c_long), ('reserved', ctypes.c_ulong * 7)]


@lru_cache(maxsize=1)
def _darwin_function():
    if (sys.platform != 'darwin' or ctypes.sizeof(ctypes.c_void_p) != 8
            or ctypes.sizeof(_DarwinSiginfo) != 104 or ctypes.alignment(_DarwinSiginfo) != 8):
        raise RuntimeError('managed image helpers require non-reaping child status support')
    try:
        library = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        # Intel Darwin headers select the UNIX2003 alias; arm64 uses waitid.
        function = getattr(library, 'waitid$UNIX2003', None) or library.waitid
    except (OSError, AttributeError) as error:
        raise RuntimeError('macOS non-reaping child status API unavailable') from error
    function.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_DarwinSiginfo), ctypes.c_int]
    function.restype = ctypes.c_int
    return function


def ensure_available():
    if os.name != 'posix' or not all(hasattr(os, field) for field in WAIT_FIELDS):
        raise RuntimeError('managed image helpers require non-reaping child status support')
    if not callable(getattr(os, 'waitid', None)):
        _darwin_function()


def _darwin_peek(pid, options):
    function = _darwin_function()
    for _ in range(3):
        info = _DarwinSiginfo()  # WNOHANG needs a zeroed si_pid on older systems.
        if function(os.P_PID, pid, ctypes.byref(info), options) == 0:
            return info if info.pid else None
        code = ctypes.get_errno()
        if code != errno.EINTR:
            raise OSError(code, os.strerror(code))
    raise InterruptedError(errno.EINTR, 'child status check interrupted')


def peek(pid) -> int | None:
    if type(pid) is not int or not 1 <= pid <= 2**31 - 1:
        raise ValueError('child status requires one positive child PID')
    ensure_available()
    options = os.WEXITED | os.WNOHANG | os.WNOWAIT
    native = getattr(os, 'waitid', None)
    if callable(native):
        info = native(os.P_PID, pid, options)
        if info is None or not info.si_pid:
            return None
        identity, code, status = info.si_pid, info.si_code, info.si_status
    else:
        info = _darwin_peek(pid, options)
        if info is None:
            return None
        identity, code, status = info.pid, info.code, info.status
    if identity != pid:
        raise RuntimeError('child status returned a different PID')
    return status if code == os.CLD_EXITED else -status
