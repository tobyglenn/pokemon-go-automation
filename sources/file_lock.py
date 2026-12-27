"""Cross-process locks for the fleet's ordinary local lock files."""
import os

if os.name != "nt":
    from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
else:
    import ctypes
    from ctypes import wintypes
    import errno
    import msvcrt

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
    _FAIL_IMMEDIATELY, _EXCLUSIVE = 1, 2
    _ERROR_LOCK_VIOLATION = 33

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _lock = _kernel.LockFileEx
    _unlock = _kernel.UnlockFileEx
    _unlock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                        wintypes.DWORD, ctypes.POINTER(_Overlapped)]
    _lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, *_unlock.argtypes[1:]]
    _lock.restype = _unlock.restype = wintypes.BOOL

    def flock(file, operation: int) -> None:
        """Lock one byte well past metadata so other processes can read the PID."""
        fd = file if isinstance(file, int) else file.fileno()
        handle = msvcrt.get_osfhandle(fd)
        offset = _Overlapped(OffsetHigh=1)
        mode = operation & ~LOCK_NB
        if mode == LOCK_UN:
            ok = _unlock(handle, 0, 1, 0, ctypes.byref(offset))
        elif mode in (LOCK_EX, LOCK_SH):
            flags = _EXCLUSIVE if mode == LOCK_EX else 0
            if operation & LOCK_NB:
                flags |= _FAIL_IMMEDIATELY
            ok = _lock(handle, flags, 0, 1, 0, ctypes.byref(offset))
        else:
            raise ValueError("Unsupported lock mode")
        if not ok:
            error = ctypes.get_last_error()
            if error == _ERROR_LOCK_VIOLATION:
                raise BlockingIOError(errno.EAGAIN, "Another process owns the lock")
            raise ctypes.WinError(error)
