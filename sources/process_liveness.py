"""Read-only process liveness check with Unix signal-zero error semantics."""
import os


def check_pid(pid: int) -> None:
    """Raise ProcessLookupError when a process no longer exists."""
    if pid <= 0:
        raise ProcessLookupError(pid)
    if os.name != "nt":
        os.kill(pid, 0)
        return

    # On Windows os.kill(pid, 0) terminates the process with exit code zero.
    import _winapi

    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
    except OSError as error:
        if error.winerror == 87:  # ERROR_INVALID_PARAMETER for a nonexistent PID
            raise ProcessLookupError(pid) from error
        raise
    try:
        if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0:
            raise ProcessLookupError(pid)
    finally:
        _winapi.CloseHandle(handle)
