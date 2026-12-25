"""Bounded, single-owner SQLite writes used by the dashboard UI.

The factory must open a fresh legacy-transaction connection on the worker.
Callers retain their CacheLease until stopped and connection_closed are set, submit only trusted DB
operations with job-owned arguments, and apply receipts on their UI thread.
Do not pass live UI dictionaries, BodyReferences, connections or cursors.

Each operation gets one outer transaction. Existing ``with connection`` helpers
use inner savepoints rather than accidentally committing the entire operation.
Optional read-only preparation may build request-owned metadata before commit;
it never publishes a receipt. Ordinary failures retain the post-commit fallback.
Optional post-commit collection is read-only and cannot turn a committed write
into a failed-write receipt. Unknown commit outcomes stop admission: they need
a cache reread, never a blind retry or a success/failure acknowledgement.
"""
from dataclasses import dataclass
import math
import queue
import sqlite3
import threading


_LEGACY_TRANSACTIONS = getattr(sqlite3, 'LEGACY_TRANSACTION_CONTROL', -1)


def _message(error):
    try:
        detail = str(error)
    except BaseException:
        detail = ''
    return (type(error).__name__ + ': ' + ''.join(
        character if character.isprintable() else ' ' for character in detail[:1000]))[:1024]


@dataclass(frozen=True)
class WriteResult:
    key: object
    outcome: str  # committed, failed (no retained write), cancelled, unknown
    value: object = None
    error: str = ''
    state: object = None
    state_error: str = ''


@dataclass(frozen=True)
class _Request:
    key: object
    operation: object
    collect: object
    prepare: object = None


class _Transaction:
    """Small facade for current cache/flag helpers, not a security boundary."""
    def __init__(self, connection):
        self._connection, self._scopes, self._sequence = connection, [], 0

    @staticmethod
    def _check_sql(sql):
        # Current write helpers need DML/queries, not schema changes or their
        # own transaction control. Reject unsupported/comment-prefixed forms;
        # this facade is for trusted helpers, not a general SQL sandbox.
        words = sql.lstrip().split(None,1) if isinstance(sql,str) else []
        if not words:
            raise ValueError('write operation requires a DML/query statement')
        if words[0].lower() not in {'select','insert','update','delete','replace','with','explain'}:
            raise ValueError('write operation cannot control transactions or connection settings')

    def execute(self, sql, *args, **kwargs):
        self._require_transaction()
        self._check_sql(sql)
        return self._connection.execute(sql, *args, **kwargs)

    def executemany(self, sql, *args, **kwargs):
        self._require_transaction()
        self._check_sql(sql)
        return self._connection.executemany(sql, *args, **kwargs)

    def getlimit(self, category):
        return self._connection.getlimit(category)

    @property
    def total_changes(self):
        return self._connection.total_changes

    def _require_transaction(self):
        if not self._connection.in_transaction:
            raise RuntimeError('write operation lost its outer transaction')

    def __enter__(self):
        self._require_transaction()
        self._sequence += 1
        name = f'owned_write_scope_{self._sequence}'
        self._connection.execute('SAVEPOINT ' + name).close()
        self._scopes.append(name)
        return self

    def __exit__(self, kind, error, traceback):
        name = self._scopes.pop()
        if kind is not None and not self._connection.in_transaction:
            return False  # Preserve an SQLite error that already rolled back.
        if kind is not None:
            self._connection.execute('ROLLBACK TO ' + name).close()
        self._connection.execute('RELEASE ' + name).close()
        return False


class SerialWrites:
    """FIFO admission bounded through completion *and* unconsumed receipts.

    Construction, submit and poll never wait for SQLite. close requests a stop
    and returns whether the owning connection/thread actually stopped within
    the requested time. An already-running operation can commit despite an
    interrupt; its real receipt is preserved even after close. Queued operations
    are cancelled. No journal/durability setting, retry, network or lease policy
    is changed here. The caller's factory owns those existing policies.
    """
    def __init__(self, factory, *, max_pending=8, initialize=None):
        if not callable(factory) or type(max_pending) is not int or not 1 <= max_pending <= 64:
            raise ValueError('writer requires a connection factory and 1..64 pending slots')
        if initialize is not None and not callable(initialize):raise ValueError('writer initializer must be callable')
        self.ready, self.stopped, self.connection_closed = threading.Event(), threading.Event(), threading.Event()
        self.received=threading.Event()
        self._requests, self._results = queue.Queue(max_pending), queue.Queue(max_pending)
        self._lock, self._handle_lock = threading.RLock(), threading.Lock()
        self._pending, self._connection = {}, None
        self._closing, self._active, self._error = False, False, ''
        self._factory, self._maximum = factory, max_pending
        self._initialize=initialize
        self.thread = threading.Thread(target=self._run, name='Cache writes', daemon=False)
        try:
            self.thread.start()
        except BaseException:
            self._closing = True
            self.ready.set()
            self.connection_closed.set()
            self.stopped.set()
            raise

    @property
    def pending(self):
        with self._lock:
            return tuple(self._pending)

    @property
    def active(self):
        with self._lock:
            return self._active

    @property
    def closed(self):
        with self._lock:
            return self._closing

    @property
    def error(self):
        with self._lock:
            return self._error

    def submit(self, key, operation, *, collect=None, prepare=None):
        """Prepare returns only a candidate; collect still runs after commit.

        With prepare, collect receives a third argument: its successful return
        value, or None after preparation failure. Without prepare the original
        two-argument collection API is unchanged.
        """
        hash(key)
        if (not callable(operation) or collect is not None and not callable(collect)
                or prepare is not None and not callable(prepare)):
            raise ValueError('writer operations and collectors must be callable')
        with self._lock:
            if self._closing or key in self._pending or len(self._pending) >= self._maximum:
                return False
            self._pending[key] = True
            self._requests.put_nowait(_Request(key, operation, collect, prepare))
            return True

    def poll(self, limit=1):
        if type(limit) is not int or not 1 <= limit <= 64:
            raise ValueError('writer poll limit must be between 1 and 64')
        results = []
        with self._lock:
            for _ in range(limit):
                try:
                    result = self._results.get_nowait()
                except queue.Empty:
                    break
                self._results.task_done()
                del self._pending[result.key]
                results.append(result)
            if self._results.empty():self.received.clear()
        return results

    def _publish(self, result):
        with self._lock:
            self._results.put_nowait(result)
            self.received.set()

    def _stop_admission(self, error=''):
        with self._lock:
            if error and not self._error:
                self._error = error
            if self._closing:
                return
            self._closing = True
            while True:
                try:
                    request = self._requests.get_nowait()
                except queue.Empty:
                    break
                if request is not None:
                    self._publish(WriteResult(request.key, 'cancelled', error=error))
                self._requests.task_done()
            self._requests.put_nowait(None)

    def close(self, timeout=.25):
        if type(timeout) not in (int, float) or not 0 <= timeout <= 10 or not math.isfinite(timeout):
            raise ValueError('writer close timeout must be finite and between zero and ten seconds')
        self._stop_admission()
        # The owner clears/closes the handle under this same lock. Cross-thread
        # interrupt is allowed, but an interrupt/close lifetime race is not.
        with self._handle_lock:
            if self._connection is not None:
                self._connection.interrupt()
        if threading.current_thread() is not self.thread and self.thread.ident is not None:
            self.thread.join(timeout)
        return self.stopped.is_set() and self.connection_closed.is_set()

    def _perform(self, connection, request):
        begun = committing = False
        prepared = None
        try:
            connection.execute('BEGIN IMMEDIATE').close()
            begun = True
            transaction = _Transaction(connection)
            value = request.operation(transaction)
            if transaction._scopes or not connection.in_transaction:
                raise RuntimeError('write operation ended or left open its transaction scope')
            if isinstance(value, (_Transaction, sqlite3.Connection, sqlite3.Cursor)):
                raise TypeError('write operation must return materialized values, not SQLite handles')
            if request.prepare is not None:
                # Optional work may read its uncommitted result, but cannot
                # acknowledge it. Ordinary preparation failures fall back to
                # post-commit collection; a lost outer transaction must not
                # be mistaken for a committed mutation.
                preparation_error = None
                try:
                    connection.execute('PRAGMA query_only=ON').close()
                    prepared = request.prepare(connection, value)
                    if isinstance(prepared, (_Transaction, sqlite3.Connection, sqlite3.Cursor)):
                        raise TypeError('state preparation must return materialized values, not SQLite handles')
                except BaseException as error:
                    prepared = None  # Even a late failure invalidates its candidate.
                    preparation_error = error
                finally:
                    try:
                        connection.execute('PRAGMA query_only=OFF').close()
                    except BaseException:
                        self._stop_admission('Writer state preparation could not restore its connection.')
                        raise
                if not connection.in_transaction:
                    if preparation_error is not None:
                        raise preparation_error
                    raise RuntimeError('state preparation ended its write transaction')
                preparation_error = None
            committing = True
            connection.commit()
            if connection.in_transaction:
                raise RuntimeError('write commit did not end its transaction')
        except BaseException as error:
            # A re-raised preparation exception points back to this frame.
            # Keeping it in a local would retain the request/payload until GC.
            preparation_error = None
            message, outcome = _message(error), 'failed'
            try:
                if connection.in_transaction:
                    connection.rollback()
                    if connection.in_transaction:
                        outcome = 'unknown'
                elif begun and (committing or getattr(error, 'sqlite_errorcode', None) != sqlite3.SQLITE_INTERRUPT):
                    # COMMIT can fail after SQLite has left transaction mode;
                    # absence of a transaction does not prove a rollback.
                    outcome = 'unknown'
            except BaseException as rollback_error:
                outcome = 'unknown'
                message += '; rollback: ' + _message(rollback_error)
            return WriteResult(request.key, outcome, error=message[:1024])
        state, state_error = None, ''
        if request.collect is not None:
            try:
                connection.execute('PRAGMA query_only=ON').close()
                state = (request.collect(connection, value, prepared) if request.prepare is not None else
                         request.collect(connection, value))
                if connection.in_transaction:
                    raise RuntimeError('state collector left an open transaction')
                if isinstance(state, (_Transaction, sqlite3.Connection, sqlite3.Cursor)):
                    raise TypeError('state collector must return materialized values')
            except BaseException as error:
                state, state_error = None, _message(error)
            finally:
                try:
                    if connection.in_transaction:
                        connection.rollback()
                    connection.execute('PRAGMA query_only=OFF').close()
                except BaseException as error:
                    state, state_error = None, _message(error)
                    self._stop_admission('Writer state collection could not restore its connection.')
        return WriteResult(request.key, 'committed', value=value, state=state, state_error=state_error)

    def _run(self):
        connection = None
        try:
            connection = self._factory()
            if (connection.in_transaction or
                    getattr(connection, 'autocommit', _LEGACY_TRANSACTIONS) != _LEGACY_TRANSACTIONS):
                raise ValueError('writer factory must return an idle legacy-transaction connection')
            with self._handle_lock:
                self._connection = connection
            if self._initialize is not None:self._initialize(connection)
            self.ready.set()
            while True:
                request = self._requests.get()
                try:
                    if request is None:
                        break
                    with self._lock:
                        cancelled, self._active = self._closing, not self._closing
                    if cancelled:
                        self._publish(WriteResult(request.key, 'cancelled'))
                    else:
                        result = self._perform(connection, request)
                        self._publish(result)
                        if result.outcome == 'unknown':
                            self._stop_admission('Writer outcome is unknown; reread the cache before retrying.')
                        del result
                    with self._lock:
                        self._active = False
                finally:
                    self._requests.task_done()
                    del request  # An idle get must not retain the previous payload/callback.
        except BaseException as error:
            self._stop_admission(_message(error))
        finally:
            with self._handle_lock:
                self._connection = None
            # Detach first, then close on the owner without holding the handle
            # lock through a possible final checkpoint. close(timeout=0) must
            # still return promptly and report stopped=False during that work.
            if connection is not None:
                try:
                    connection.close()
                except BaseException as error:
                    with self._lock:
                        self._error = self._error or _message(error)
                else:
                    self.connection_closed.set()
            else:
                self.connection_closed.set()
            self.ready.set()
            self.stopped.set()
