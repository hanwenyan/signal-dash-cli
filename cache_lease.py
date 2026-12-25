"""Nonblocking ownership of a disk cache across dashboard processes."""

import errno
import fcntl
import os
from pathlib import Path
import stat
import threading


class LeasePin:
    """An explicit duplicated flock owner, closed only after its DB owner closes."""
    def __init__(self,fd):
        self.fd,self._lock=fd,threading.Lock()

    def close(self):
        with self._lock:
            if self.fd is not None:
                os.close(self.fd)
                self.fd=None

    def pin(self):
        with self._lock:
            if self.fd is None:raise RuntimeError('Cache lease pin is closed')
            return LeasePin(os.dup(self.fd))


class CacheBusy(Exception):
    """Another dashboard process owns this cache; do not read or write it."""


class CacheLease:
    def __init__(self, cache: Path | str) -> None:
        self.path = None if str(cache) == ':memory:' else Path(cache).resolve()
        self.fd: int | None = None

    def __enter__(self):
        if self.fd is not None:
            raise RuntimeError('Cache lease is already held')
        if self.path is None:
            return self
        path = self.path.with_name(self.path.name + '.lock')
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError('Cache lock must be a regular file')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as error:
            os.close(fd)
            if isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EAGAIN):
                raise CacheBusy from None
            raise
        self.fd = fd
        return self

    def pin(self):
        if self.path is None:return LeasePin(None)
        if self.fd is None:raise RuntimeError('Cache lease is not held')
        return LeasePin(os.dup(self.fd))

    def __exit__(self, *args):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        # Keep the file: unlinking a live lock could admit a second owner.
