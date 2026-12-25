"""Cancellable archive parsing with bounded main-thread SQLite body batches.

Workers receive immutable text/JSON packets, never a SQLite connection, live
item dictionaries, or BodyReferences. Only the UI publishes search results.
"""

from collections import OrderedDict
from dataclasses import dataclass, field
import json
import queue
import sqlite3
import sys
import threading
import time

from content_cache import retained_size
from item_store import BodyReference, body_digest


BODY_BATCH_BYTES = 512 * 1024
BODY_BATCH_ITEMS = 64
BODY_BATCH_QUEUE = 2
BODY_PUMP_SECONDS = 0.004
MATCH_CACHE_BYTES = 2 * 1024 * 1024
MATCH_CACHE_ENTRIES = 8192


@dataclass
class SearchJob:
    generation: int
    terms: tuple[str, ...]
    indices: tuple[int, ...]
    batches: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=BODY_BATCH_QUEUE))
    cancelled: threading.Event = field(default_factory=threading.Event)
    next_index: int = 0
    processed: int = 0
    ended: bool = False

    def cancel(self) -> None:
        self.cancelled.set()
        while True:
            try:
                self.batches.get_nowait()
            except queue.Empty:
                return


@dataclass(frozen=True)
class SearchOutcome:
    answers: tuple[tuple[int, bool | None], ...]
    unavailable: int


@dataclass(frozen=True)
class ArchivedBody:
    uri: str
    source_id: str
    item_id: str


def scan_batches(job: SearchJob, extract_text) -> SearchOutcome | None:
    answers = []
    unavailable = 0
    connection = None
    active_uri = ''
    try:
        while not job.cancelled.is_set():
            try:
                batch = job.batches.get(timeout=0.05)
            except queue.Empty:
                continue
            if batch is None:
                return SearchOutcome(tuple(answers), unavailable)
            for index, metadata, payload, serialized, digest in batch:
                if job.cancelled.is_set():
                    return None
                original = body = text = row = None
                try:
                    missing = tuple(term for term in job.terms if term not in metadata)
                    if not missing:
                        matched = True
                    else:
                        if isinstance(payload, ArchivedBody):
                            if active_uri != payload.uri or connection is None:
                                if connection is not None:
                                    connection.close()
                                connection = None
                                connection = sqlite3.connect(payload.uri, uri=True, timeout=0.05)
                                connection.execute('PRAGMA query_only = ON')
                                connection.execute('PRAGMA cache_size = -1024')
                                active_uri = payload.uri
                            cursor = connection.execute('SELECT data FROM items WHERE source_id = ? AND item_id = ?',
                                                        (payload.source_id, payload.item_id))
                            try:
                                row = cursor.fetchone()
                                payload = row[0] if row is not None else None
                            finally:
                                cursor.close()
                        if payload is None:
                            raise ValueError('Body unavailable')
                        if serialized:
                            original = json.loads(payload)
                            if not isinstance(original, dict):
                                raise ValueError('Invalid cached item')
                            body = str(original.get('body', ''))
                            if body_digest(body) != digest:
                                raise ValueError('Body changed during refresh')
                        else:
                            body = payload
                        if job.cancelled.is_set():
                            return None
                        text = extract_text(body).casefold()
                        matched = all(term in text for term in missing)
                    answers.append((index, matched))
                except sqlite3.Error as error:
                    # A locked/unreadable archive must not incur one timeout
                    # for every retained row. Fail once and offer recovery.
                    raise RuntimeError('Archive read failed') from error
                except (json.JSONDecodeError, TypeError, ValueError):
                    answers.append((index, None))
                    unavailable += 1
                finally:
                    original = body = text = row = None
                job.processed += 1
            # Do not retain the previous raw batch while waiting for the next one.
            batch = payload = None
        return None
    finally:
        if connection is not None:
            connection.close()


def match_key(item: dict) -> tuple:
    reference = item.get('_body_ref')
    digest = reference.digest if isinstance(reference, BodyReference) else body_digest(str(item.get('body', '')))
    return (id(item), item.get('title', ''), item.get('sender', ''), item.get('source', ''),
            digest, id(reference) if isinstance(reference, BodyReference) else None)


def body_packet(index: int, item: dict, terms: tuple[str, ...]) -> tuple:
    metadata = ' '.join((item.get('title', ''), item.get('sender', ''), item.get('source', ''))).casefold()
    if all(term in metadata for term in terms):
        return index, metadata, '', False, ''
    reference = item.get('_body_ref')
    if not isinstance(reference, BodyReference):
        return index, metadata, str(item.get('body', '')), False, ''
    connection = reference.store.connection
    payload = None
    if connection is not None and reference.store.readonly_uri:
        payload = ArchivedBody(reference.store.readonly_uri, reference.source_id, reference.item_id)
    elif connection is not None:
        try:
            cursor = connection.execute('SELECT data FROM items WHERE source_id = ? AND item_id = ?',
                                        (reference.source_id, reference.item_id))
            try:
                row = cursor.fetchone()
                payload = row[0] if row is not None else None
            finally:
                cursor.close()
        except sqlite3.Error:
            pass
    return index, metadata, payload, True, reference.digest


class ArchiveSearch:
    """One query, one parsing worker, one latest queued job, bounded raw batches."""

    def __init__(self, *, extract_text, visible, worker_factory) -> None:
        self._extract_text, self._visible, self._worker_factory = extract_text, visible, worker_factory
        self._worker = None
        self._job: SearchJob | None = None
        self._submitted = False
        self._generation = 0
        self._rows: list[dict] = []
        self._signature: tuple = ()
        self._matches: dict[int, bool | None] = {}
        self._cache: OrderedDict[tuple, tuple[bool, int]] = OrderedDict()
        self._cache_bytes = 0
        self._query: tuple = ()
        self.key: tuple | None = None
        self.items: list[dict] = []
        self.pending = False
        self.unavailable = 0
        self.error = ''
        self.closed = False

    @property
    def progress(self) -> tuple[int, int]:
        return (self._job.processed, len(self._job.indices)) if self._job else (0, 0)

    def cache_stats(self) -> dict:
        return {'entries': len(self._cache), 'max_entries': MATCH_CACHE_ENTRIES,
                'estimated_bytes': self._cache_bytes, 'max_bytes': MATCH_CACHE_BYTES}

    def _cancel(self) -> None:
        if self._job:
            self._job.cancel()
        self._job, self._submitted = None, False
        self._generation += 1

    def clear(self) -> None:
        self._cancel()
        self._rows, self.items, self._signature = [], [], ()
        self._matches.clear()
        self._cache.clear()
        self._cache_bytes = 0
        self._query, self.key = (), None
        self.pending, self.unavailable, self.error = False, 0, ''
        if self._worker:
            self._worker.poll()  # Drop completed obsolete results, including errors.

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.clear()
        if self._worker:
            self._worker.close()
            self._worker = None

    def _remember(self, key: tuple, matched: bool) -> None:
        cost = retained_size((key, matched), MATCH_CACHE_BYTES)
        if cost > MATCH_CACHE_BYTES:
            return
        previous = self._cache.pop(key, None)
        if previous:
            self._cache_bytes -= previous[1]
        while self._cache and (len(self._cache) >= MATCH_CACHE_ENTRIES or self._cache_bytes + cost > MATCH_CACHE_BYTES):
            _, (_, removed) = self._cache.popitem(last=False)
            self._cache_bytes -= removed
        self._cache[key] = matched, cost
        self._cache_bytes += cost

    def _poll(self) -> None:
        if not self._worker:
            return
        for result in self._worker.poll():
            if result.key != ('search', str(self._generation)) or not self._job:
                continue
            if result.error or not isinstance(result.value, SearchOutcome):
                self.error = 'Search failed. Change / Search or press r to reload this source.'
            else:
                self.unavailable = result.value.unavailable
                for index, matched in result.value.answers:
                    self._matches[index] = matched
                    if matched is not None:
                        self._remember(self._signature[index], matched)
                # Cached matches also cover unchanged rows removed/re-added by
                # Unread, Saved, or source visibility changes in this query.
                self.items = [row for index, row in enumerate(self._rows) if self._matches.get(index)]
            self._job.cancel()
            self._job = None
            self.pending, self._submitted = False, False

    def _pump(self) -> None:
        job = self._job
        if not job or not self._submitted:
            return
        deadline = time.monotonic() + BODY_PUMP_SECONDS
        while not job.batches.full() and not job.ended:
            if job.next_index >= len(job.indices):
                job.batches.put_nowait(None)
                job.ended = True
                break
            batch = []
            cost = 0
            while job.next_index < len(job.indices):
                index = job.indices[job.next_index]
                packet = body_packet(index, self._rows[index], job.terms)
                batch.append(packet)
                cost += sys.getsizeof(packet[2])
                job.next_index += 1
                if len(batch) >= BODY_BATCH_ITEMS or cost >= BODY_BATCH_BYTES or time.monotonic() >= deadline:
                    break
            # A batch can exceed its byte target by one complete article.
            # Never truncate oversized content to enforce a cache budget.
            job.batches.put_nowait(tuple(batch))
            if time.monotonic() >= deadline:
                break

    def update(self, items: list[dict], query: str, include_filtered: bool = False, *, scope: str = '') -> list[dict]:
        if self.closed:
            raise RuntimeError('Search session is closed')
        self._poll()
        terms = tuple(query.casefold().split())
        rows = [row for row in items if self._visible(row, include_filtered)]
        if not terms:
            if self.key is not None:
                self.clear()
            self.items = rows
            return self.items
        query_key = scope, terms
        if self._query != query_key:
            self.clear()
            self._query = query_key
        signature = tuple(match_key(row) for row in rows)
        key = query_key, signature
        if self.key != key:
            self._cancel()
            self.key, self._rows, self._signature = key, rows, signature
            self.items, self.unavailable, self.error = [], 0, ''
            self._matches = {index: self._cache[stamp][0] for index, stamp in enumerate(signature) if stamp in self._cache}
            missing = tuple(index for index, stamp in enumerate(signature) if stamp not in self._cache)
            if missing:
                self._job = SearchJob(self._generation, terms, missing)
                self.pending = True
            else:
                self.items = [row for index, row in enumerate(rows) if self._matches.get(index)]
                self.pending = False
        if self._job and not self._submitted:
            if self._worker is None:
                self._worker = self._worker_factory(max_pending=2)
            self._submitted = self._worker.submit(('search', str(self._generation)), scan_batches,
                                                 self._job, self._extract_text, replace_queued=True)
        self._pump()
        self._poll()
        return self.items
