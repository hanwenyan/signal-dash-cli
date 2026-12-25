"""Bounded cooperation between UI read frames and CPU-only background work.

No worker stops indefinitely: one checkpoint waits at most two milliseconds,
then may progress even if a read frame remains active. The UI never waits.
"""
import threading


WAIT_SECONDS = .002
_idle = threading.Event()
_idle.set()
_lock = threading.Lock()
_active = 0
_local = threading.local()


class Turn:
    def __init__(self):
        global _active
        self.owner, self.closed = threading.get_ident(), False
        with _lock:
            _active += 1
            _local.depth = getattr(_local, 'depth', 0) + 1
            _idle.clear()

    def close(self):
        global _active
        if threading.get_ident() != self.owner:
            raise RuntimeError('read priority changed thread owner')
        if self.closed:
            return
        with _lock:
            self.closed = True
            _local.depth -= 1
            _active -= 1
            if not _active:
                _idle.set()


def checkpoint():
    if not getattr(_local, 'depth', 0) and not _idle.is_set():
        _idle.wait(WAIT_SECONDS)
