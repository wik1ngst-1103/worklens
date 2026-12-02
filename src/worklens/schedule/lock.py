"""Non-blocking inter-process file lock (``<data_dir>/run.lock``) for ``run-due``."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def acquire(path: Path) -> Iterator[bool]:
    """Try to take the lock at ``path`` without waiting; yields whether it was acquired.

    The lock belongs to the open file (not the process), so a second ``acquire`` in the
    same process also gets ``False`` while the first is held. It is released on exit (and
    by the OS if the process dies).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        locked = _try_lock(fd)
        try:
            yield locked
        finally:
            if locked:
                try:
                    _unlock(fd)
                except OSError:
                    pass
    finally:
        os.close(fd)
