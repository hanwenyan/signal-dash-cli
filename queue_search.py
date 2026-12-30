"""Cancellable full-body search over paged queues, without materializing them.

Workers own their SQLite handles. Each metadata batch closes its SELECT before
body parsing, so a long search cannot hold a read lock across a UI refresh.
Results retain compact row IDs rather than complete item/body dictionaries.
"""

from array import array
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
import sqlite3
import threading

from content_cache import retained_size
from item_store import BodyStore, BodyUnavailable, item_body
from queue_store import PAGE_SIZE, QueueRows, QueueStore
import source_groups
import story_keys


SEARCH_BATCH_ITEMS = 256
MATCH_CACHE_ENTRIES = 8192
MATCH_CACHE_BYTES = 2 * 1024 * 1024


@dataclass
class SearchJob:
    uri: str
    settings: tuple
    plan: object
    terms: tuple[str, ...]
    total: int
    cancelled: threading.Event = field(default_factory=threading.Event)
    processed: int = 0


@dataclass(frozen=True)
class SearchOutcome:
    identities: array
    unavailable: int
    groups: dict[int, array] = field(default_factory=dict)


class MatchCache:
    """Worker-owned, bounded across successive queries and flag-only changes."""
    def __init__(self):
        self.entries = OrderedDict()
        self.bytes = 0

    def get(self, key):
        found = self.entries.get(key)
        if found is not None:
            self.entries.move_to_end(key)
            return found[0]
        return None

    def remember(self, key, value):
        cost = retained_size((key, value), MATCH_CACHE_BYTES)
        if cost > MATCH_CACHE_BYTES:
            return
        previous = self.entries.pop(key, None)
        if previous:
            self.bytes -= previous[1]
        while self.entries and (len(self.entries) >= MATCH_CACHE_ENTRIES or self.bytes + cost > MATCH_CACHE_BYTES):
            _, (_, removed) = self.entries.popitem(last=False)
            self.bytes -= removed
        self.entries[key] = value, cost
        self.bytes += cost


def scan(job, extract_text, deduplicate, matches):
    connection = store = body_store = None
    answers = array('q')
    groups, positions = {}, []
    member_search = job.plan.order == 'position, ident' and not job.plan.raw
    unavailable = 0

    def matches_row(row):
        nonlocal unavailable
        reference = row['_body_ref']
        metadata = ' '.join((row.get('title', ''), row.get('sender', ''), row.get('source', ''))).casefold()
        stamp = job.terms, reference.source_id, reference.item_id, reference.digest, metadata
        matched = matches.get(stamp)
        if matched is None:
            missing = tuple(term for term in job.terms if term not in metadata)
            try:
                text = extract_text(item_body(row, strict=True)).casefold() if missing else ''
                matched = all(term in text for term in missing)
            except (BodyUnavailable, TypeError, ValueError):
                unavailable += 1
                matched = None
            if matched is not None:
                matches.remember(stamp, matched)
        return matched
    try:
        connection = sqlite3.connect(job.uri, uri=True, timeout=0.05)
        connection.execute('PRAGMA query_only = ON')
        connection.execute('PRAGMA cache_size = -1024')
        connection.set_progress_handler(lambda: int(job.cancelled.is_set()), 2000)
        body_store = BodyStore(connection)
        store = QueueStore(connection, [], body_store, settings=job.settings, deduplicate=deduplicate)
        anchor = None
        while not job.cancelled.is_set():
            sql, arguments = job.plan.key_page(SEARCH_BATCH_ITEMS, after=anchor)
            cursor = connection.execute(sql, arguments)
            try:
                ordered_keys = cursor.fetchall()
            finally:
                cursor.close()
            keys = [key[:2] for key in ordered_keys]
            if not keys:
                if member_search:
                    answers = array('q', (identity for _, identity in sorted(positions)))
                return SearchOutcome(answers, unavailable, groups)
            anchor = ordered_keys[-1]
            del ordered_keys
            # load_keys also closes its SELECT before any body read or parsing.
            members = {} if member_search else None
            rows = store.load_keys(job.plan, keys, member_positions=members)
            if len(rows) != len(keys):
                raise RuntimeError('Search snapshot changed; restart the query')
            for (identity, _), row in zip(keys, rows):
                if job.cancelled.is_set():
                    return None
                if member_search:
                    # Physical sources historically search each supplied version
                    # before merging matches. Searching only the representative
                    # loses terms and can attach the wrong version's body.
                    matching = []
                    for member in row.get('_group_items', [row]):
                        if job.cancelled.is_set():
                            return None
                        if matches_row(member):
                            matching.append(members[member['_source_id'], member['_item_id']])
                    if matching:
                        first, position = matching[0]
                        positions.append((position, first))
                        if len(matching) > 1:
                            groups[first] = array('q', (value for value, _ in matching))
                    member = matching = None
                elif matches_row(row):
                    answers.append(identity)
                job.processed += 1
            del keys, rows, row, members
        return None
    except sqlite3.Error as error:
        if job.cancelled.is_set():
            return None
        raise RuntimeError('Archive read failed') from error
    finally:
        if store:
            store.close()
        if body_store:
            body_store.close()
        if connection:
            connection.close()


class MatchedRows(Sequence):
    def __init__(self, rows, identities, groups=None):
        self.rows, self.identities = rows, identities
        self.groups = groups or {}
        self._identity = object()  # A request can retain this token without retaining the search rows.
        self._pages = OrderedDict()
        self._page_loans = {}
        self._bytes = 0
        self._token = rows.token

    def __len__(self):
        return len(self.identities)

    def next_unread(self, index):
        unread = self.rows.unread_identities(self.identities[index + 1:])
        return next((position for position, identity in enumerate(self.identities[index + 1:], index + 1)
                     if identity in unread), None)

    def unread_targets(self, *, last=None):
        return self.rows.unread_targets(self.identities if last is None else self.identities[:last + 1])

    def cached_item(self,index):
        if type(index) is not int or index<0 or self.rows.token!=self._token:return None
        start=index//PAGE_SIZE*PAGE_SIZE
        cached=self._pages.get(start)
        values=cached[0] if cached else self._page_loans.get(start,())
        return values[index%PAGE_SIZE] if index%PAGE_SIZE<len(values) else None

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError('search index out of range')
        if (cached:=self.cached_item(index)) is not None:
            start=index//PAGE_SIZE*PAGE_SIZE
            if start in self._pages:self._pages.move_to_end(start)
            return cached
        token = self.rows.token
        if token != self._token:
            for result, _ in self._pages.values():
                for row in result:
                    self.rows.store.remember_media(row)
            self._pages.clear()
            self._page_loans.clear()
            self._bytes = 0
            self._token = token
        start = index // PAGE_SIZE * PAGE_SIZE
        if self.rows.store.require_cached:
            from queue_store import MetadataPending
            raise MetadataPending()
        if start not in self._pages:
            result = self.read_page(start)
            cost = self.rows.store.page_cost((self._token, start), result)
            if cost <= self.rows.store.max_bytes:
                while self._pages and (len(self._pages) >= 4 or self._bytes + cost > self.rows.store.max_bytes):
                    _, (evicted, removed) = self._pages.popitem(last=False)
                    for row in evicted:
                        self.rows.store.remember_media(row)
                    self._bytes -= removed
                self._pages[start] = result, cost
                self._bytes += cost
            else:
                return result[index % PAGE_SIZE]
        self._pages.move_to_end(start)
        return self._pages[start][0][index % PAGE_SIZE]

    def read_page(self,start):
        """Read a complete matched page once, including oversized member groups."""
        ids = tuple(self.identities[start:start + PAGE_SIZE])
        query = self.rows.query_plan
        member_search = bool(self.rows.source_id) and not self.rows.raw
        sql = (query.base + ' SELECT ident, group_key FROM eligible WHERE ident IN (' + ','.join('?' for _ in ids) + ')'
               if member_search else query.keys_sql(ids))
        cursor = self.rows.store.connection.execute(sql, query.arguments + ids)
        try:
            keys = dict(cursor)
        finally:
            cursor.close()
        matching = tuple(member for identity in ids for member in self.groups.get(identity, (identity,))) if member_search else None
        result = self.rows.store.load_keys(query, [(identity, keys[identity]) for identity in ids if identity in keys], identities=matching)
        if len(result) != len(ids):
            raise RuntimeError('Search snapshot changed; restart the query')
        return result

    def remove(self, item):
        self._page_loans.clear()
        targets = item.get('_group_items', [item])
        for member in targets:
            cursor = self.rows.store.connection.execute('SELECT rowid FROM items WHERE source_id = ? AND item_id = ?',
                                                       (member['_source_id'], member['_item_id']))
            try:
                found = cursor.fetchone()
            finally:
                cursor.close()
            if found:
                try:
                    self.identities.remove(found[0])
                    self.groups.pop(found[0], None)
                except ValueError:
                    pass
        for result, _ in self._pages.values():
            for row in result:
                self.rows.store.remember_media(row)
        self._pages.clear()
        self._bytes = 0

    def find_index(self, previous):
        if self.rows.store.require_cached:
            from queue_store import MetadataPending
            raise MetadataPending()
        for member in previous.get('_group_items', [previous]):
            cursor = self.rows.store.connection.execute('SELECT rowid FROM items WHERE source_id = ? AND item_id = ?',
                                                       (member.get('_source_id'), member.get('_item_id')))
            try:
                found = cursor.fetchone()
            finally:
                cursor.close()
            if found:
                try:
                    return self.identities.index(found[0])
                except ValueError:
                    pass
        reference = previous.get('_body_ref')
        if reference and reference.story_url:
            query = self.rows.query_plan
            cursor = self.rows.store.connection.execute(query.winners + ' SELECT ident FROM winners WHERE group_key = ?',
                                                       query.arguments + ('url:' + story_keys.group_key(previous, reference.story_url),))
            try:
                found = cursor.fetchone()
            finally:
                cursor.close()
            if found:
                try:
                    return self.identities.index(found[0])
                except ValueError:
                    pass
        return None


class QueueSearch:
    def __init__(self, *, extract_text, deduplicate, worker_factory):
        self.extract_text, self.deduplicate, self.worker_factory = extract_text, deduplicate, worker_factory
        self._worker = self._job = None
        self._matches = MatchCache()
        self._generation = 0
        self._submitted = False
        self.key = None
        self.items = []
        self.pending = False
        self.unavailable = 0
        self.error = ''

    @property
    def progress(self):
        return (self._job.processed, self._job.total) if self._job else (0, 0)

    def clear(self):
        if self._job:
            self._job.cancelled.set()
        self._generation += 1
        self._job = None
        self._submitted = False
        self.key = None
        self.items = []
        self.pending, self.unavailable, self.error = False, 0, ''

    def close(self):
        self.clear()
        if self._worker:
            self._worker.close()
        # The match cache is owned by the active worker until it exits. Do not
        # mutate it on the UI thread while a cancelled scan is still running.
        self._matches = MatchCache()

    def flags_changed(self, item, flag, value):
        if self.pending or flag == 'saved':
            # Saved items bypass source filters. Removing that exception may
            # change the representative or members of a matching group. Rescan
            # off-thread instead of indexing a stale search snapshot.
            self.clear()
        elif isinstance(self.items, MatchedRows) and (
            (flag == 'hidden' and value) or
            (flag == 'read' and value and source_groups.is_unread_view(self.items.rows.view)) or
            (flag == 'saved' and not value and self.items.rows.view == 'saved')
        ):
            self.items.remove(item)

    def update(self, rows, query, include_filtered=False, *, scope=''):
        terms = tuple(query.casefold().split())
        if not terms:
            if self.key is not None:
                self.clear()
            return rows
        if not isinstance(rows, QueueRows):
            # Only Source health uses an in-memory list in the paged UI. Its
            # bounded diagnostics are not a full archive/body search.
            stamp = scope, terms, tuple((row.get('title'), row.get('body')) for row in rows)
            if self.key != stamp:
                self.clear()
                self.key = stamp
                self.items = [row for row in rows if all(term in ' '.join((row.get('title', ''), row.get('source', ''),
                              self.extract_text(row.get('body', '')))).casefold() for term in terms)]
            return self.items
        stamp = scope, terms, rows.search_token
        if self.key != stamp:
            self.clear()
            self.key = stamp
            if not rows.store.body_store.readonly_uri:
                self.error = 'Archive search requires a file-backed cache.'
                return self.items
            self._job = SearchJob(rows.store.body_store.readonly_uri, rows.store.settings, rows.query_plan, terms, len(rows))
            if self._worker is None:
                self._worker = self.worker_factory(max_pending=2)
            self.pending = True
        if self._worker:
            for result in self._worker.poll():
                if result.key != ('paged-search', str(self._generation)) or self._job is None:
                    continue
                if result.error or not isinstance(result.value, SearchOutcome):
                    self.error = 'Search failed. Change / Search or press r to reload this source.'
                    self.items = []
                else:
                    self.unavailable = result.value.unavailable
                    self.items = MatchedRows(rows, result.value.identities, result.value.groups)
                self.pending = False
                self._job = None
                self._submitted = False
            if self._job and not self._submitted:
                # Completed obsolete jobs can briefly fill the worker's limit.
                # Poll them and retry without requiring another user gesture.
                self._submitted = self._worker.submit(('paged-search', str(self._generation)), scan, self._job,
                                                       self.extract_text, self.deduplicate, self._matches, replace_queued=True)
        return self.items
