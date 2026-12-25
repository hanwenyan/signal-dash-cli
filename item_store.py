"""Session-scoped, byte-bounded access to complete archived item bodies.

Queue entries hold BodyReferences, never a second body copy. SQLite's original
JSON remains the source of truth. Each store stays on its connection's owning
thread; the UI and search worker use separate stores and SQLite handles.
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3

from content_cache import byte_lru_cache


BODY_CACHE_BYTES = 8 * 1024 * 1024
BODY_CACHE_ENTRIES = 64


def body_digest(body: str) -> str:
    return hashlib.sha256(body.encode('utf-8', errors='surrogatepass')).hexdigest()


class BodyUnavailable(ValueError):
    """The referenced snapshot is unavailable; do not substitute another body."""


@dataclass(frozen=True, eq=False)
class BodyReference:
    store: 'BodyStore'
    source_id: str
    item_id: str
    digest: str
    story_url: str

    def load(self, *, validate_current: bool = False) -> str:
        return self.store.read(self.source_id, self.item_id, self.digest, validate_current=validate_current)


class BodyStore:
    def __init__(self, connection: sqlite3.Connection, *, max_bytes: int = BODY_CACHE_BYTES,
                 max_entries: int = BODY_CACHE_ENTRIES) -> None:
        self.connection: sqlite3.Connection | None = connection
        self._record_octets = True
        cursor = connection.execute('PRAGMA database_list')
        try:
            filename = next((row[2] for row in cursor if row[1] == 'main'), '')
        finally:
            cursor.close()
        # An immutable address, not a connection. Search may open its own
        # read-only handle on its worker thread; private :memory: caches cannot.
        self.readonly_uri = Path(filename).resolve().as_uri() + '?mode=ro' if filename else ''
        # A per-session wrapper, not a global cache whose keys retain `self`
        # and every SQLite connection from previous dashboard sessions.
        self._read = byte_lru_cache(maxsize=max_entries, max_bytes=max_bytes)(self._load)

    def _load(self, source_id: str, item_id: str, digest: str) -> str:
        if self.connection is None:
            raise BodyUnavailable('Article cache is closed. Restart the dashboard to read this item.')
        cursor = self.connection.execute('SELECT data FROM items WHERE source_id = ? AND item_id = ?',
                                         (source_id, item_id))
        try:
            row = cursor.fetchone()
        finally:
            cursor.close()
        if row is None:
            raise BodyUnavailable('This cached item is no longer available. Select another item or refresh the source.')
        payload = json.loads(row[0])
        if not isinstance(payload, dict):
            raise BodyUnavailable('Article cache contains invalid content. Refresh the source to reload it.')
        body = str(payload.get('body', ''))
        if body_digest(body) != digest:
            raise BodyUnavailable('This item changed during refresh. Select it again to read the updated content.')
        return body

    def read(self, source_id: str, item_id: str, digest: str, *, validate_current: bool = False) -> str:
        if self.connection is None:
            raise BodyUnavailable('Article cache is closed. Restart the dashboard to read this item.')
        return self._load(source_id, item_id, digest) if validate_current else self._read(source_id, item_id, digest)

    def cache_stats(self) -> dict[str, int]:
        return self._read.cache_stats()

    def record_bytes(self, source_id: str, item_id: str) -> int:
        """Encoded snapshot size, without transferring/parsing article JSON."""
        if self.connection is None:
            raise BodyUnavailable('Article cache is closed.')
        arguments = source_id, item_id
        try:
            expression = 'octet_length(data)' if self._record_octets else 'length(CAST(data AS BLOB))'
            cursor = self.connection.execute(f'SELECT {expression} FROM items WHERE source_id = ? AND item_id = ?', arguments)
        except sqlite3.OperationalError as error:
            if not self._record_octets or 'no such function: octet_length' not in str(error):
                raise
            self._record_octets = False  # Compatibility with older SQLite builds.
            cursor = self.connection.execute('SELECT length(CAST(data AS BLOB)) FROM items WHERE source_id = ? AND item_id = ?', arguments)
        try:
            row = cursor.fetchone()
            return (row[0] or 0) if row else 0
        finally:
            cursor.close()

    def close(self) -> None:
        self._read.cache_clear()
        self.connection = None
        self.readonly_uri = ''


def item_body(item: dict, *, strict: bool = False) -> str:
    reference = item.get('_body_ref')
    if not isinstance(reference, BodyReference):
        return item.get('body', '')
    try:
        return reference.load(validate_current=strict)
    except BodyUnavailable as error:
        if strict:
            raise
        return str(error)
    except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError):
        if strict:
            raise
        return 'Article cache could not be read. Refresh the source to reload this item.'


def item_body_key(item: dict) -> str:
    reference = item.get('_body_ref')
    return reference.digest if isinstance(reference, BodyReference) else item.get('body', '')
