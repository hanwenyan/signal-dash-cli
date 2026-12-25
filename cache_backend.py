"""Local cache concurrency policy; keep durability and guard WAL-reset fixes."""
from pathlib import Path
import queue
import sqlite3
import threading
import time


def wal_reset_fixed(version=None) -> bool:
    version = sqlite3.sqlite_version_info if version is None else version
    if not isinstance(version, tuple) or len(version) != 3 or any(type(part) is not int for part in version):
        return False
    return (version >= (3, 51, 3) or
            version[:2] == (3, 50) and version[2] >= 7 or
            version[:2] == (3, 44) and version[2] >= 6)


def configure(connection) -> None:
    # Private :memory: stores cannot use WAL and keep their existing path.
    if not next(row[2] for row in connection.execute('PRAGMA database_list') if row[1] == 'main'):
        return
    # Do not trade correctness for speed on SQLite versions with the 2026
    # WAL-reset corruption bug. A leased owner remains the sole cache writer.
    fixed = wal_reset_fixed()
    desired = 'WAL' if fixed else 'DELETE'
    mode = connection.execute('PRAGMA journal_mode=' + desired).fetchone()[0].lower()
    if not fixed and mode == 'wal':
        raise sqlite3.OperationalError('This SQLite runtime cannot safely use the existing WAL cache; upgrade SQLite.')
    # Keep default FULL durability and automatic checkpoints. No weaker
    # synchronous mode, exclusive locking, or unbounded checkpoint deferral.
    connection.execute('PRAGMA synchronous=FULL')
    connection.execute('PRAGMA wal_autocheckpoint=1000')


def describe(connection) -> dict:
    mode = connection.execute('PRAGMA journal_mode').fetchone()[0].lower()
    fixed = wal_reset_fixed()
    notice = ''
    if mode != 'memory':
        if not fixed:
            notice = ('This SQLite runtime lacks the WAL-reset fix but the cache uses WAL. Upgrade SQLite before writable use.'
                      if mode == 'wal' else 'SQLite lacks the WAL-reset fix. Rollback journaling keeps compatibility but background reads '
                      'can delay writes. Upgrade SQLite to 3.51.3+ or a patched 3.50.7/3.44.6 release for WAL.')
        elif mode != 'wal':
            notice = 'WAL is unavailable on this cache. Background reads can delay writes; use a local disk with WAL support.'
    return {'sqlite': sqlite3.sqlite_version, 'journal': mode, 'wal_reset_fixed': fixed,
            'synchronous': connection.execute('PRAGMA synchronous').fetchone()[0],
            'automatic_checkpoint_pages': connection.execute('PRAGMA wal_autocheckpoint').fetchone()[0],
            'notice': notice}


def inspect(path: Path) -> dict:
    # Read metadata only: no schema migration, source config, provider access,
    # item contents, cache creation, or printed cache path.
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.05)
    try:
        connection.execute('PRAGMA query_only=ON')
        return describe(connection)
    finally:
        connection.close()


class Checkpoints:
    """One passive checkpoint off the UI; no source/flag writes or payloads.

    Automatic checkpoints remain enabled unless the patched-runtime worker has
    opened its own connection successfully. Close joins it before cache release.
    """
    def __init__(self, writer, *, checkpoint=None):
        self.writer, self.notice = writer, ''
        self.active = self.pending = self.closed = False
        self.requests, self.results = queue.Queue(maxsize=1), queue.Queue()
        self.thread, self.worker_connection = None, None
        self.ready, self.worker_ok = threading.Event(), False
        self.last_changes, self.retry_at, self.incomplete = -1, 0.0, False
        self.previous = writer.execute('PRAGMA wal_autocheckpoint').fetchone()[0]
        if not wal_reset_fixed() or writer.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            return
        path = next(row[2] for row in writer.execute('PRAGMA database_list') if row[1] == 'main')
        if not path:
            return
        self.uri = Path(path).as_uri() + '?mode=rw'
        self.wal = Path(path + '-wal')
        self.threshold = 32 + 1000 * (writer.execute('PRAGMA page_size').fetchone()[0] + 24)
        self.checkpoint = checkpoint or (lambda connection: connection.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone())
        self.thread = threading.Thread(target=self._run, name='Cache checkpoint', daemon=False)
        self.thread.start()
        if not self.ready.wait(.5) or not self.worker_ok:
            self.notice = 'Background checkpoints unavailable; automatic checkpoints remain enabled.'
            self.close()
            return
        try:
            writer.execute('PRAGMA wal_autocheckpoint=0')
            self.active = True
        except sqlite3.Error:
            self.notice = 'Background checkpoints unavailable; automatic checkpoints remain enabled.'
            self.close()

    def _run(self):
        connection = None
        try:
            connection = sqlite3.connect(self.uri, uri=True, timeout=.05)
            connection.execute('PRAGMA synchronous=FULL')
            self.worker_connection, self.worker_ok = connection, True
        except Exception:
            if connection is not None:
                connection.close()
            return
        finally:
            self.ready.set()
        try:
            while self.requests.get() is not None:
                try:
                    result = self.checkpoint(connection)
                    if not isinstance(result, tuple) or len(result) != 3 or any(type(value) is not int for value in result):
                        result = None
                except Exception:
                    result = None
                if not self.closed:
                    self.results.put(result)
        finally:
            self.worker_connection = None
            connection.close()

    def tick(self, now=None):
        if not self.active or self.closed:
            return
        now = time.monotonic() if now is None else now
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            pass
        else:
            self.pending = False
            self.incomplete = bool(result and (result[0] or result[1] > result[2]))
            self.retry_at = now + 1
            if result is None:
                self.notice = 'Background checkpoint failed; automatic checkpointing restored. Check cache storage.'
                self.close()
                return
        if self.pending or now < self.retry_at:
            return
        changes = self.writer.total_changes
        if changes == self.last_changes and not self.incomplete:
            return
        self.last_changes = changes
        try:
            size = self.wal.stat().st_size
        except FileNotFoundError:
            size = 0
        except OSError:
            self.notice = 'Cache journal could not be inspected; automatic checkpointing restored.'
            self.close()
            return
        if size >= self.threshold or self.incomplete:
            self.pending = True
            self.requests.put_nowait(True)

    def needs_poll(self, now=None):
        now = time.monotonic() if now is None else now
        return self.active and (not self.results.empty() or
            not self.pending and now >= self.retry_at and
            (self.writer.total_changes != self.last_changes or self.incomplete))

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.thread:
            while True:
                try:
                    self.requests.get_nowait()
                except queue.Empty:
                    break
            self.requests.put_nowait(None)
            # A passive checkpoint already copying committed pages finishes;
            # never release the cache lease while its connection still lives.
            self.thread.join()
        if self.active:
            self.writer.execute(f'PRAGMA wal_autocheckpoint={self.previous}')
        self.active = self.pending = False
        while True:
            try:
                self.results.get_nowait()
            except queue.Empty:
                break
