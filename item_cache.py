"""Feed items in SQLite: schema, prepared rows, refresh commits, history limits and flags."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import NamedTuple

import author_mutes
import cache_backend
import cache_projection
from cache_snapshot import PreparedItems, PreparedRow
import feed_identity
import financial_observations
import flag_writes
from item_content import deduplicate_items, enrich_media, filter_values, story_url, timestamp_seconds
from item_store import body_digest, BodyReference, BodyStore, item_body
import queue_store
import read_priority
import story_keys
import story_urls

_source_prepare_lock = threading.Lock()
SOURCE_PREPARE_BURST_SECONDS = .002
SOURCE_PREPARE_PAUSE_SECONDS = .001
MAX_ERROR_LENGTH = 1024
RSS_HISTORY_DAYS = 30
MAX_RSS_HISTORY_ITEMS = 500
TODAY_SECONDS = 24 * 60 * 60
# Derived metadata can be rebuilt without altering original JSON or item state.
# Bump when media extraction or canonical story URL semantics change.
ITEM_SUMMARY_VERSION = 2
HTTP_STATE_FIELDS = ("request_key", "etag", "last_modified", "content_at", "cache_available", "feed_digest", "date_available", "finance_articles")
HISTORY_SOURCE_TYPES = {"rss", "index", "huggingface", "sec"}


class SourceRefresh(NamedTuple):
    # None is an HTTP 304 or a validated identical feed/index selection,
    # never an empty source snapshot. feed_digest distinguishes the latter.
    items: list[dict[str, str]] | PreparedItems | None
    request_key: str = ""
    etag: str = ""
    last_modified: str = ""
    # Track fetch identity even when the response has no reusable validators.
    attempt_key: str = ""
    feed_digest: str = ""
    finance_articles: str = ""


def unread_day_limit(source: dict[str, str]) -> int:
    """Days before an unread post is marked read; ad-hoc sources have no limit."""
    return int(source.get("unread_days") or 0) if source["type"] in HISTORY_SOURCE_TYPES else 0


def expire_unread(connection: sqlite3.Connection, source_id: str, days: int, now: float) -> int:
    """Mark old unread posts read. The caller owns the transaction.

    Age is the publication date, because some feeds list their whole archive on
    every fetch. Undated posts age from when the feed last listed them. Saved
    and hidden posts are left alone; nothing is deleted here.
    """
    if days <= 0:
        return 0
    cursor = connection.execute(
        "UPDATE items SET read = 1 WHERE source_id = ? AND read = 0 AND saved = 0 AND hidden = 0 "
        "AND COALESCE(queue_time, updated_at) < ?", (source_id, now - days * TODAY_SECONDS))
    try:
        return cursor.rowcount
    finally:
        cursor.close()


def history_retains_unread(source: dict[str, str]) -> bool:
    return source["type"] in HISTORY_SOURCE_TYPES and source.get("retain_unread", "True") == "True"


def item_id(source_id: str, item: dict[str, str]) -> str:
    if (item.get('_kind')=='feed' and item.get('_source_id')==source_id
            and isinstance(item.get('_item_id'),str) and item['_item_id']):
        return item['_item_id']  # A resolved cache address outranks descriptive fields.
    if (item.get('_kind')=='feed' and not item.get('_announcement_id')
            and feed_identity.valid(item.get('_feed_id_key')) and feed_identity.valid(item.get('_feed_origin_key'))):
        key = item.get('_feed_variant_key')
        return feed_identity.native_id(source_id,key if feed_identity.valid(key) else item['_feed_id_key'])
    return legacy_item_id(source_id,item)


def legacy_item_id(source_id: str, item: dict[str, str]) -> str:
    if item.get("_kind") == "filing" and item.get("id"):
        identity = "\0".join((source_id, "sec", item["id"]))
    elif item.get("_kind") == "release-note" and item.get("id"):
        identity = "\0".join((source_id, "release-note", item["id"]))
    elif item.get("_kind") == "feed" and item.get("_announcement_id"):
        identity = "\0".join((source_id, "announcement", item["_announcement_id"]))
    else:
        title_key = item.get("title", "")
        if item.get("_kind") == "feed" and isinstance(item.get("_feed_title_key"), str):
            # A recovered Atom headline keeps the old title-based identity,
            # so existing read/save/hide state and selection need no migration.
            title_key = item["_feed_title_key"]
        url_key=item.get('_feed_url_key') if item.get('_kind')=='feed' else None
        video_key=item.get('_feed_video_key') if item.get('_kind')=='feed' else None
        identity = "\0".join((source_id, url_key if isinstance(url_key,str) else item.get("url", ""), title_key,
                              video_key if isinstance(video_key,str) else item.get("video", "")))
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


def open_cache(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    try:
        cache_backend.configure(connection)
        with connection:
            # SQLite DDL does not start a transaction implicitly. Schema,
            # indexes and triggers must either all upgrade or all roll back.
            connection.execute("BEGIN")
            _initialize_cache(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _initialize_cache(connection: sqlite3.Connection) -> None:
    author_mutes.initialize(connection)
    connection.execute(
        """CREATE TABLE IF NOT EXISTS items (
            source_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            data TEXT NOT NULL,
            read INTEGER NOT NULL DEFAULT 0,
            saved INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL,
            PRIMARY KEY (source_id, item_id)
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS source_state (
            source_id TEXT PRIMARY KEY,
            refreshed_at REAL,
            error TEXT NOT NULL DEFAULT '',
            checked_at REAL,
            newest_at REAL,
            item_count INTEGER,
            request_key TEXT NOT NULL DEFAULT '',
            etag TEXT NOT NULL DEFAULT '',
            last_modified TEXT NOT NULL DEFAULT '',
            content_at REAL,
            attempt_key TEXT NOT NULL DEFAULT '',
            failures INTEGER NOT NULL DEFAULT 0
        )"""
    )
    if "hidden" not in {row[1] for row in connection.execute("PRAGMA table_info(items)")}:
        connection.execute("ALTER TABLE items ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    item_columns = {row[1] for row in connection.execute("PRAGMA table_info(items)")}
    if "summary" not in item_columns:
        connection.execute("ALTER TABLE items ADD COLUMN summary TEXT")
    if "summary_version" not in item_columns:
        connection.execute("ALTER TABLE items ADD COLUMN summary_version INTEGER NOT NULL DEFAULT 0")
    for name, kind in queue_store.PROJECTION_COLUMNS:
        if name not in item_columns:
            connection.execute(f"ALTER TABLE items ADD COLUMN {name} {kind}")
    # Refreshes prepend an ordering range instead of shifting every archived
    # row. The partial index keeps retention checks off saved/hidden bodies.
    connection.execute("CREATE INDEX IF NOT EXISTS items_source_position ON items (source_id, position)")
    feed_identity.initialize(connection, ITEM_SUMMARY_VERSION)
    connection.execute(
        """CREATE INDEX IF NOT EXISTS items_unsaved_position ON items (source_id, position, updated_at DESC)
           WHERE saved = 0 AND hidden = 0"""
    )
    connection.execute(
        """CREATE INDEX IF NOT EXISTS items_read_position ON items (source_id, position, updated_at DESC)
           WHERE read = 1 AND saved = 0 AND hidden = 0"""
    )
    predicate = f'hidden = 0 AND queue_version = {queue_store.PROJECTION_VERSION}'
    previous_predicates = ('hidden = 0 AND queue_version = 2', 'hidden = 0 AND queue_version = 3')
    story_columns = 'queue_story, source_id, position'
    old_story_covering = story_columns + ', read, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'
    story_covering = old_story_covering + ', queue_finance'
    # Preserve lookup prefixes, but let key scans/filter probes stay on the
    # metadata indexes instead of visiting rows containing article JSON.
    cache_projection.ensure_index(connection, 'items_queue_story',
        story_covering,
        predicate, legacy_shapes=tuple((story_columns, where) for where in
            ('hidden = 0 AND queue_version = 1', *previous_predicates, predicate)) +
            tuple((old_story_covering, where) for where in (previous_predicates[-1], predicate)))
    for name, columns in (('items_queue_time', 'queue_time DESC, source_id, position'),
                          ('items_queue_until', 'queue_until DESC, source_id, position')):
        cache_projection.ensure_index(connection, name, columns, predicate,
                                      ('hidden = 0 AND queue_version = 1', *previous_predicates))
    unread_columns = 'read, COALESCE(queue_time,0) DESC, source_id, position'
    old_unread_covering = unread_columns + ', queue_story, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'
    unread_covering = old_unread_covering + ', queue_finance'
    cache_projection.ensure_index(connection, 'items_unread_order',
        unread_covering,
        predicate, legacy_shapes=tuple((unread_columns, where) for where in (*previous_predicates, predicate)) +
            tuple((old_unread_covering, where) for where in (previous_predicates[-1], predicate)))
    cache_projection.ensure_index(connection, 'items_today_order',
                                  'COALESCE(queue_time,0) DESC, source_id, position', predicate, previous_predicates)
    cache_projection.ensure_index(connection, 'items_author_filter',
                                  'source_id, queue_author, queue_story', predicate + ' AND saved = 0',
                                  tuple(where + ' AND saved = 0' for where in previous_predicates))
    cache_projection.ensure_index(connection, 'items_missing_projection', 'source_id, item_id',
        f'(summary IS NULL OR summary_version != {ITEM_SUMMARY_VERSION} OR queue_version != {queue_store.PROJECTION_VERSION})',
        ('hidden = 0 AND (summary IS NULL OR summary_version != 1 OR queue_version != 1)',
         '(summary IS NULL OR summary_version != 1 OR queue_version != 2)',
         '(summary IS NULL OR summary_version != 1 OR queue_version != 3)'))
    # An older dashboard can still update the original JSON after a downgrade.
    # Invalidate its derived summary even if updated_at happens to be equal.
    # Normal writes replace data and summary together; flag-only writes do not.
    for name,desired,legacy in cache_projection.source_trigger_definitions()[:2]:
        cache_projection.ensure_trigger(connection,name,desired,legacy)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(source_state)")}
    for name, kind in (("checked_at", "REAL"), ("newest_at", "REAL"), ("item_count", "INTEGER"),
                       ("request_key", "TEXT NOT NULL DEFAULT ''"), ("etag", "TEXT NOT NULL DEFAULT ''"),
                       ("last_modified", "TEXT NOT NULL DEFAULT ''"), ("content_at", "REAL"),
                       ("attempt_key", "TEXT NOT NULL DEFAULT ''"), ("failures", "INTEGER NOT NULL DEFAULT 0"),
                       ("feed_digest", "TEXT NOT NULL DEFAULT ''"), ("newest_published", "TEXT"),
                       ("finance_articles", "TEXT NOT NULL DEFAULT ''"),
                       ("oldest_at", "REAL"), ("oldest_published", "TEXT"), ("dated_count", "INTEGER")):
        if name not in columns:
            connection.execute(f"ALTER TABLE source_state ADD COLUMN {name} {kind}")
    if "checked_at" not in columns:
        connection.execute("UPDATE source_state SET checked_at = refreshed_at WHERE error = ''")
    # Older builds and explicit cache mutations cannot leave a trusted feed
    # fingerprint attached to different rows. Flag-only changes do not affect
    # source content. A successful snapshot restores its digest atomically.
    for _,sql,_ in cache_projection.source_trigger_definitions()[2:]:
        connection.execute(sql)


def item_summary(item: dict[str, str]) -> str:
    metadata = {key: value for key, value in item.items() if key not in {"body", "_body_ref"}}
    body = item_body(item, strict=True)
    enriched = {**metadata, "body": body}
    enrich_media(enriched)
    for key in ("image", "images", "video"):
        if key in enriched:
            metadata[key] = enriched[key]
        else:
            metadata.pop(key, None)
    metadata["_body_digest"] = body_digest(body)
    metadata["_story_url"] = story_url(enriched)
    feed_identity.summarize(metadata)
    return json.dumps(metadata)


def note_review_digest(item: dict[str, str]) -> str:
    """Only complete publisher-note fingerprints can reopen a read entry."""
    return story_keys.review_digest(item)


def prepare_cache_items(source_id: str, items: list[dict[str, str]], projected_ids: dict[int, str] | None = None,
                        *, cooperative: bool = False) -> PreparedItems:
    """Prepare complete source rows with no SQLite, terminal or flag access.

    Workers own fresh full source records. BodyReferences must be resolved on
    their store's owning thread before preparation; never send them to a worker.
    The worker wrapper opts into cooperative pauses between complete rows.
    A large individual row can exceed the burst target; this is not a deadline.
    """
    if any(isinstance(item.get("_body_ref"), BodyReference) for item in items):
        raise ValueError("Cache preparation requires complete source records, not body references")
    rows = []
    newest, newest_published = None, ""
    oldest, oldest_published, dated_count = None, "", 0
    next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS if cooperative else None
    for position, item in enumerate(items):
        summary = item_summary(item)
        address = (projected_ids or {}).get(position)
        if (not address and item.get('_kind')=='feed' and item.get('_source_id')==source_id
                and isinstance(item.get('_item_id'),str) and item['_item_id']):
            address = item['_item_id']
        # Explicit cache references select an existing row, not another round
        # of publisher-ID inference (including unmatched historical variants).
        feed = None if address else feed_identity.prepare(source_id, item, summary, legacy_item_id)
        projection = queue_store.projection(summary, timestamp_seconds)
        published = projection[1]
        if published is not None:
            dated_count += 1
            # The complete publisher field stays in the original row. Health
            # labels only need day precision, not arbitrarily large comments.
            label = str(item.get('published', ''))
            if len(label) > 128:
                label = ''  # Day-only labels are always ten characters.
            if newest is None or published > newest:
                newest, newest_published = published, label
            if oldest is None or published < oldest:
                oldest, oldest_published = published, label
        rows.append(PreparedRow(address or
                                (feed_identity.native_id(source_id,feed.variant if feed.conflict else feed.publisher) if feed else item_id(source_id,item)),
                                json.dumps(item), summary, projection, note_review_digest(item),feed,
                                financial_observations.prepare(item)))
        if next_yield is not None and position + 1 < len(items) and time.monotonic() >= next_yield:
            # Worker-only CPU bursts otherwise repeatedly compete with small
            # UI SQLite steps. A short positive pause lets those steps finish;
            # sleep(0) did not relieve this contention in the measured probe.
            read_priority.checkpoint()
            time.sleep(SOURCE_PREPARE_PAUSE_SECONDS)
            next_yield = time.monotonic() + SOURCE_PREPARE_BURST_SECONDS
    return feed_identity.prepare_snapshot(PreparedItems(
        source_id, tuple(rows), newest, ITEM_SUMMARY_VERSION, queue_store.PROJECTION_VERSION,
        newest_published, oldest, oldest_published, dated_count))


def prepare_source_items(source_id: str, items: list[dict[str, str]]) -> PreparedItems:
    """Keep fetches parallel, but admit one cooperative CPU preparer at a time.

    Waiting source workers block without spinning or touching SQLite. The UI's
    synchronous cache callers do not take this lock or introduce pauses.
    """
    with _source_prepare_lock:
        return prepare_cache_items(source_id, items, cooperative=True)


# Trusted current summaries contain the full-note hash without the article
# body. Older/invalid derived metadata falls back to the original cached row.
ITEM_UPSERT_PREFIX = f"""INSERT INTO items (source_id, item_id, position, data, read, saved, hidden, updated_at,
    summary, summary_version, {','.join(queue_store.PROJECTION_NAMES)})
    VALUES """
ITEM_UPSERT_ROW = f"(?, ?, ?, ?, 0, 0, 0, ?, ?, ?, {','.join('?' for _ in queue_store.PROJECTION_NAMES)})"
ITEM_RETAIN_ROW = ITEM_UPSERT_ROW.replace('?, ?, ?, ?,', "?, ?, ?, json_set(?, '$._finance_article', ?),", 1)
ITEM_UPSERT_UPDATE = f""" ON CONFLICT(source_id, item_id) DO UPDATE SET
    position = excluded.position, data = excluded.data, updated_at = excluded.updated_at,
    read = CASE WHEN ? != '' AND items.read = 1 AND
        CASE WHEN items.summary_version = {ITEM_SUMMARY_VERSION}
                AND items.queue_version = {queue_store.PROJECTION_VERSION} AND json_valid(items.summary)
                AND json_extract(items.summary, '$._note_digest') IS NOT NULL
            THEN json_extract(items.summary, '$._note_digest') IS NOT ?
            ELSE CASE WHEN NOT json_valid(items.data) THEN 1
                WHEN json_extract(items.data, '$._note_digest') IS NOT NULL
                THEN json_extract(items.data, '$._note_digest') IS NOT ?
                ELSE json_extract(items.data, '$.title') IS NOT json_extract(excluded.data, '$.title')
                    OR json_extract(items.data, '$.body') IS NOT json_extract(excluded.data, '$.body')
            END
        END THEN 0 ELSE items.read END,
    summary = excluded.summary, summary_version = excluded.summary_version,
    {','.join(name + ' = excluded.' + name for name in queue_store.PROJECTION_NAMES)}"""
ITEM_UPSERT_SQL = ITEM_UPSERT_PREFIX + ITEM_UPSERT_ROW + ITEM_UPSERT_UPDATE
ITEM_UPSERT_BIND_BYTES = 2 * 1024 * 1024


def upsert_prepared_items(connection: sqlite3.Connection, prepared: PreparedItems, start: int, now: float,
                          retained_finance=None) -> None:
    """Bounded VALUES batches avoid a Python/GIL round-trip per SQLite row.

    Keep incoming order, including duplicate IDs and their read-state changes.
    Only consecutive rows sharing the same review digest and retained-hint
    shape can share UPDATE bindings; distinct notes keep per-row semantics. Binding
    references reuse the already prepared strings, not copies of article JSON.
    Also cap a conservative UTF-8 payload estimate; a single oversized original
    still writes intact on its own, never truncated to satisfy a batch budget.
    Powers of two keep each row form's cached statement shapes to seven.
    """
    retained_finance = retained_finance or {}
    limit = connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    offset = 0
    while offset < len(prepared.rows):
        review = prepared.rows[offset].review_digest
        retaining = offset in retained_finance
        row_sql = ITEM_RETAIN_ROW if retaining else ITEM_UPSERT_ROW
        parameters_per_row = row_sql.count('?')
        batch_size = max(1, min(64, (limit - 3) // parameters_per_row))
        end, payload_bytes = offset, 0
        arguments = []
        while (end < len(prepared.rows) and end - offset < batch_size
               and prepared.rows[end].review_digest == review and (end in retained_finance) == retaining):
            row = prepared.rows[end]
            values = (prepared.source_id, row.identity, start + end, row.data,
                      *((retained_finance[end],) if retaining else ()), now,
                      row.summary, prepared.summary_version, *row.projection)
            # Four bytes/character bounds UTF-8 without encoding/copying large
            # strings just to measure them. This is not a total RSS bound.
            cost = sum(4 * len(value) for value in values if isinstance(value, str))
            if end > offset and payload_bytes + cost > ITEM_UPSERT_BIND_BYTES:
                break
            arguments.extend(values)
            payload_bytes += cost
            end += 1
        # Cached SQLite statements retain their last bindings after reset.
        # Arbitrary 1..64-row statements kept dozens of article batches alive.
        # Consume the largest power-of-two prefix instead: seven SQL shapes,
        # preserving the exact same order, byte cap and per-note bindings.
        size = 1 << ((end - offset).bit_length() - 1)
        end = offset + size
        del arguments[size * parameters_per_row:]
        sql = ITEM_UPSERT_PREFIX + ','.join([row_sql] * (end - offset)) + ITEM_UPSERT_UPDATE
        connection.execute(sql, (*arguments, review, review, review)).close()
        offset = end


ITEM_METADATA_SQL = f"""UPDATE items SET summary = ?, summary_version = ?,
    {','.join(name + ' = ?' for name in queue_store.PROJECTION_NAMES)}
    WHERE source_id = ? AND item_id = ?"""


def finalize_prepared_metadata(connection: sqlite3.Connection, prepared: PreparedItems, start: int) -> None:
    """Keep a current import ready even if an older-writer trigger invalidated it.

    The disjoint position range covers only incoming rows. Reuse the worker's
    serialized metadata; do not load/parse originals or repair protected history.
    """
    if not prepared.rows:
        return
    sql = """SELECT item_id FROM items INDEXED BY items_source_position
        WHERE source_id = ? AND position >= ? AND position < ?
        AND (summary IS NULL OR summary_version IS NOT ? OR queue_version IS NOT ?)"""
    arguments = (prepared.source_id, start, start + len(prepared), prepared.summary_version, prepared.projection_version)
    cursor = connection.execute(sql, arguments)
    try:
        missing = {row[0] for row in cursor}
    finally:
        cursor.close()
    if not missing:
        return
    # Upserts use the last occurrence of an identity. Repair that same record
    # once, even for a caller-supplied snapshot containing repeated identities.
    matching = {row.identity: row for row in prepared.rows if row.identity in missing}
    connection.executemany(ITEM_METADATA_SQL, (
        (row.summary, prepared.summary_version, *row.projection, prepared.source_id, row.identity)
        for row in matching.values()
    ))
    cursor = connection.execute(sql, arguments)
    try:
        rejected = cursor.fetchone() is not None
    finally:
        cursor.close()
    if rejected:
        raise ValueError("Source rejected prepared metadata; keeping cached content")


def cache_items(
    connection: sqlite3.Connection, source_id: str, items: list[dict[str, str]] | PreparedItems, retain_days: int = 0,
    http_state: SourceRefresh | None = None, *, retain_unread: bool = True, unread_days: int = 0,
) -> None:
    if not isinstance(retain_unread, bool):
        raise ValueError("retain_unread must be a boolean")
    # Resolve references before removing superseded unsaved rows. Source
    # workers normally supply full JSON, so only explicit projected callers
    # take this path. Never persist an unavailable-body placeholder as content.
    projected_ids = {}
    if not isinstance(items, PreparedItems) and any(isinstance(item.get("_body_ref"), BodyReference) for item in items):
        for position, item in enumerate(items):
            reference = item.get("_body_ref")
            if isinstance(reference, BodyReference):
                if isinstance(item.get("_group_items"), list):
                    raise ValueError("cache_items requires source records, not aggregated groups")
                if reference.source_id == source_id:
                    projected_ids[position] = reference.item_id
        items = [{**{key: value for key, value in item.items() if key != "_body_ref"},
                  "body": item_body(item, strict=True)} for item in items]
    prepared = items if isinstance(items, PreparedItems) else prepare_cache_items(source_id, items, projected_ids)
    if (prepared.source_id != source_id or prepared.summary_version != ITEM_SUMMARY_VERSION
            or prepared.projection_version != queue_store.PROJECTION_VERSION):
        raise ValueError("Prepared cache rows do not match this source or current metadata version")
    with connection:
        prepared, split_pages, retired_feed_ids = feed_identity.resolve(connection, prepared)
        retained_finance = {}
        if http_state is not None and http_state.finance_articles:
            prepared, retained_finance = financial_observations.retain(connection, prepared)
        first = connection.execute(
            "SELECT position FROM items WHERE source_id = ? ORDER BY position LIMIT 1", (source_id,)
        ).fetchone()
        # Positions are internal ordering keys, not row numbers. New snapshots
        # occupy a range before every old key, keeping publisher order followed
        # by historical order without touching unrelated protected records.
        snapshot_start = first[0] - len(items) if first else 0
        now = time.time()
        if retained_finance:
            upsert_prepared_items(connection, prepared, snapshot_start, now, retained_finance)
        else:
            upsert_prepared_items(connection, prepared, snapshot_start, now)
        finalize_prepared_metadata(connection, prepared, snapshot_start)
        feed_identity.split_history(connection, prepared, split_pages, timestamp_seconds, retired_feed_ids)
        # Upsert before pruning: conflicts preserve flags except the read flag
        # of a changed fixed-anchor publisher note. Save/hide remain explicit.
        expire_unread(connection, source_id, unread_days, now)
        if retain_days:
            # Feed collection must not discard a story before it is reviewed.
            # Snapshot inputs (including Gmail) keep their membership semantics.
            prunable = "source_id = ? AND saved = 0 AND hidden = 0"
            if retain_unread:
                prunable += " AND read = 1"
            connection.execute(
                f"DELETE FROM items WHERE {prunable} AND updated_at < ?",
                (source_id, now - retain_days * TODAY_SECONDS),
            )
            # A read post still in the feed stays: removed, it would return as unread.
            limited_from = snapshot_start + len(items) if retain_unread else snapshot_start
            connection.execute(
                f"""DELETE FROM items WHERE {prunable} AND position >= ? AND item_id IN (
                   SELECT item_id FROM items WHERE {prunable}
                   ORDER BY position, updated_at DESC LIMIT -1 OFFSET ?
                )""",
                (source_id, limited_from, source_id, MAX_RSS_HISTORY_ITEMS),
            )
        else:
            # Use the snapshot's disjoint ordering range, not timestamps: an
            # equal/rolled-back system clock must not keep removed messages.
            connection.execute(
                "DELETE FROM items WHERE source_id = ? AND saved = 0 AND hidden = 0 AND position >= ?",
                (source_id, snapshot_start + len(items)),
            )
        connection.execute(
            """INSERT INTO source_state (source_id, refreshed_at, checked_at, newest_at, item_count, error,
                   request_key, etag, last_modified, content_at, attempt_key, failures, feed_digest, newest_published,
                   oldest_at, oldest_published, dated_count, finance_articles)
               VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET
               refreshed_at = excluded.refreshed_at, checked_at = excluded.checked_at,
               newest_at = excluded.newest_at, item_count = excluded.item_count, error = '',
               request_key = excluded.request_key, etag = excluded.etag,
               last_modified = excluded.last_modified, content_at = excluded.content_at,
               attempt_key = excluded.attempt_key, failures = 0, feed_digest = excluded.feed_digest,
               newest_published = excluded.newest_published, oldest_at = excluded.oldest_at,
               oldest_published = excluded.oldest_published, dated_count = excluded.dated_count,
               finance_articles = excluded.finance_articles""",
            (source_id, now, now, prepared.newest_at, len(items),
             http_state.request_key if http_state else "", http_state.etag if http_state else "",
             http_state.last_modified if http_state else "", now,
             (http_state.attempt_key or http_state.request_key) if http_state else "",
             http_state.feed_digest if http_state else "", prepared.newest_published,
             prepared.oldest_at, prepared.oldest_published, prepared.dated_count,
             http_state.finance_articles if http_state else ''),
        )


def record_source_unchanged(connection: sqlite3.Connection, source_id: str, update: SourceRefresh) -> None:
    now = time.time()
    with connection:
        cursor = connection.execute(
            """UPDATE source_state SET refreshed_at = ?, checked_at = ?, error = '',
               request_key = ?, etag = ?, last_modified = ?, attempt_key = ?, failures = 0, finance_articles = ?,
               content_at = CASE WHEN ? != '' THEN ? ELSE content_at END
               WHERE source_id = ? AND content_at IS NOT NULL AND newest_published IS NOT NULL AND (? = '' OR feed_digest = ?)""",
            (now, now, update.request_key, update.etag, update.last_modified,
             update.attempt_key or update.request_key, update.finance_articles, update.feed_digest, now, source_id,
             update.feed_digest, update.feed_digest),
        )
        if cursor.rowcount != 1:
            if update.feed_digest:
                raise ValueError("Identical source response has no matching committed snapshot; keeping cached content")
            raise ValueError("HTTP 304 has no committed source snapshot; keeping cached content")


def record_source_error(connection: sqlite3.Connection, source_id: str, error: str, attempt_key: str = "") -> None:
    with connection:
        connection.execute(
            """INSERT INTO source_state (source_id, checked_at, error, attempt_key, failures) VALUES (?, ?, ?, ?, 1)
               ON CONFLICT(source_id) DO UPDATE SET checked_at = excluded.checked_at, error = excluded.error,
               failures = CASE WHEN excluded.attempt_key != '' AND excluded.attempt_key != source_state.attempt_key
                 THEN 1 ELSE MIN(source_state.failures + 1, 7) END,
               attempt_key = CASE WHEN excluded.attempt_key = '' THEN source_state.attempt_key ELSE excluded.attempt_key END""",
            (source_id, time.time(), error, attempt_key),
        )


def load_source_state(connection: sqlite3.Connection, source: dict[str, str]) -> None:
    fields = ("refreshed_at", "checked_at", "newest_at", "item_count", "error", "request_key", "etag", "last_modified", "content_at", "attempt_key", "failures", "feed_digest", "newest_published", "oldest_at", "oldest_published", "dated_count", "finance_articles")
    row = connection.execute(
        "SELECT refreshed_at, checked_at, newest_at, item_count, error, request_key, etag, last_modified, content_at, attempt_key, failures, feed_digest, newest_published, oldest_at, oldest_published, dated_count, finance_articles FROM source_state WHERE source_id = ?",
        (source["id"],),
    ).fetchone()
    source.update({f"_{field}": str(value) if value is not None else "" for field, value in zip(fields, row or (None,) * len(fields))})
    # An empty successfully parsed source is valid. A missing nonempty snapshot
    # is not; hidden-only snapshots still have rows and can be revalidated.
    exists = bool(row and (row[3] == 0 or connection.execute("SELECT 1 FROM items WHERE source_id = ? LIMIT 1", (source["id"],)).fetchone()))
    source["_cache_available"] = "1" if exists and row[8] is not None else ""
    source['_date_available'] = '1' if row and row[12] is not None else ''
    if row and row[12] is None and row[2] is not None:
        source['_newest_at'] = ''
        source['_date_notice'] = 'Cached publication age needs a full refresh; cached posts remain readable.'
    else:
        source.pop('_date_notice',None)
    if not source['_date_available']:
        # Existing content-mutation triggers invalidate newest_published for
        # the whole supplied snapshot. Optional bounds cannot outlive it.
        source['_oldest_at'] = source['_oldest_published'] = source['_dated_count'] = ''
    source.pop("_error_not_saved", None)


def commit_source_refresh(connection: sqlite3.Connection, source: dict[str, str], update: SourceRefresh) -> bool:
    """Apply one complete/unchanged result atomically; caller handles failure."""
    if not isinstance(update, SourceRefresh):
        raise TypeError("source worker returned an invalid refresh result")
    if update.items is None:
        record_source_unchanged(connection, source["id"], update)
        return False
    cache_items(connection, source["id"], update.items,
                RSS_HISTORY_DAYS if source["type"] in HISTORY_SOURCE_TYPES else 0,
                update, retain_unread=history_retains_unread(source), unread_days=unread_day_limit(source))
    return True


def record_refresh_failure(connection: sqlite3.Connection, source: dict[str, str], error: str, attempt_key: str = "") -> bool:
    """Keep a failed source visible even when writing error state also fails.

    Last-good content/validator/publication dates stay unchanged. The UI is the
    serial owner of this source state; do not load/reset its last-good fields.
    """
    error = error[:MAX_ERROR_LENGTH]
    try:
        old_failures = max(0, min(7, int(source.get("_failures") or 0)))
    except (ValueError, TypeError):
        old_failures = 0
    failures = 1 if attempt_key and attempt_key != source.get("_attempt_key", "") else min(old_failures+1, 7)
    recorded = True
    try:
        record_source_error(connection, source["id"], error, attempt_key)
    except sqlite3.Error:
        recorded = False
    source.update(_error=error, _checked_at=str(time.time()), _failures=str(failures),
                  _attempt_key=attempt_key or source.get("_attempt_key", ""))
    if recorded:
        source.pop("_error_not_saved", None)
    else:
        source["_error_not_saved"] = "1"
    return recorded


def ensure_item_summaries(connection: sqlite3.Connection, source_id: str, *, check=lambda: None) -> None:
    """Stream a legacy projection upgrade without changing original JSON/state."""
    with connection:
        _repair_item_summaries(connection, source_id, check=check)


def _cached_original(connection, source_id, stable_id):
    row = connection.execute('SELECT data FROM items WHERE source_id=? AND item_id=?', (source_id, stable_id)).fetchone()
    if row is None:
        raise ValueError('Cached original disappeared during metadata repair')
    original = json.loads(row[0])
    if not isinstance(original, dict):
        raise ValueError('Cached original is not an item object')
    return {str(key): str(value) for key, value in original.items()}


def _repair_item_summaries(connection, source_id, *, check=lambda: None):
    """Caller owns the transaction; retain only one metadata/original record."""
    check()
    pending = connection.execute(
        f"SELECT item_id, summary, summary_version, queue_digest, queue_version, queue_title, queue_author, queue_categories "
        f"FROM items WHERE source_id = ? AND (summary IS NULL OR summary_version != {ITEM_SUMMARY_VERSION} OR queue_version != {queue_store.PROJECTION_VERSION})",
        (source_id,),
    )
    try:
        for stable_id, summary, version, digest, projection_version, title, author, categories in pending:
            check()
            metadata = None
            if ((version == ITEM_SUMMARY_VERSION or version == 1 and ITEM_SUMMARY_VERSION == 2) and isinstance(summary, str)
                    and hashlib.sha256(summary.encode()).hexdigest() == digest):
                try:
                    value = json.loads(summary)
                except ValueError:
                    value = None
                if (isinstance(value, dict) and isinstance(value.get('url', ''), str)
                        and (value.get('_kind') is None or isinstance(value.get('_kind'), str))
                        and isinstance(value.get('_story_url'), str)
                        and isinstance(value.get('_body_digest'), str)
                        and re.fullmatch(r'[0-9a-f]{64}', value['_body_digest'])):
                    metadata = value
            if metadata is None:
                summary = item_summary(_cached_original(connection, source_id, stable_id))
            else:
                if version == 1 and ITEM_SUMMARY_VERSION == 2:
                    # Direct URLs are complete metadata. Reddit/Techmeme's
                    # external targets were only in the original HTML; recover
                    # those once, rather than trust their lossy old key.
                    needs_body = metadata.get('_kind') in {None, '', 'feed', 'model', 'release-note'} and story_urls.platform(metadata.get('url', ''))
                    canonical = story_url(_cached_original(connection, source_id, stable_id) if needs_body else metadata)
                    if canonical != metadata.get('_story_url'):
                        metadata['_story_url'] = canonical
                        summary = json.dumps(metadata)
                if (projection_version in {2, 3} and queue_store.PROJECTION_VERSION == 4
                        and queue_store.normalized_filters(metadata) == (title, author, categories)):
                    key = story_keys.group_key(metadata, metadata['_story_url'])
                    new_digest = hashlib.sha256(summary.encode()).hexdigest()
                    if version != ITEM_SUMMARY_VERSION or new_digest != digest:
                        connection.execute('UPDATE items SET summary=?,summary_version=?,queue_digest=?,queue_story=?,queue_version=? '
                                           'WHERE source_id=? AND item_id=?',
                            (summary, ITEM_SUMMARY_VERSION, new_digest, key,
                             queue_store.PROJECTION_VERSION, source_id, stable_id))
                    else:
                        connection.execute('UPDATE items SET queue_story=?,queue_version=? WHERE source_id=? AND item_id=?',
                                           (key, queue_store.PROJECTION_VERSION, source_id, stable_id))
                    continue
            connection.execute(
                f"UPDATE items SET summary = ?, summary_version = ?, {','.join(name + ' = ?' for name in queue_store.PROJECTION_NAMES)} WHERE source_id = ? AND item_id = ?",
                (summary, ITEM_SUMMARY_VERSION, *queue_store.projection(summary, timestamp_seconds), source_id, stable_id),
            )
        check()  # Cancellation after the last row must still precede commit.
    finally:
        pending.close()


def make_queue_store(connection, sources, body_store, *, repair=True) -> queue_store.QueueStore:
    """Skipping repair requires a gated writer bootstrap before any view reads."""
    if repair:
        for source in sources:
            if source.get('type') != 'combined':
                ensure_item_summaries(connection, source['id'])
    return queue_store.QueueStore(connection, sources, body_store,
                                  settings=queue_store.policies(sources, filter_values), deduplicate=deduplicate_items)


def cached_items(connection: sqlite3.Connection, source_id: str, *, body_store: BodyStore | None = None) -> list[dict[str, str]]:
    if body_store is not None:
        if body_store.connection is not connection:
            raise ValueError("body store must belong to the current SQLite connection")
        # Old databases keep their complete data column. Build only missing or
        # outdated summaries once, streaming each original instead of retaining
        # all bodies. A failed rebuild rolls back its summaries, not item data.
        ensure_item_summaries(connection, source_id)
    column = "summary" if body_store is not None else "data"
    rows = connection.execute(
        f"SELECT item_id, {column}, read, saved, hidden FROM items WHERE source_id = ? AND hidden = 0 ORDER BY position",
        (source_id,),
    )
    items: list[dict[str, str]] = []
    try:
        # Iterate rather than retaining every serialized body alongside all
        # decoded item dictionaries. Saved content and item order are unchanged.
        for stable_id, payload, read, saved, hidden in rows:
            item = {str(key): str(value) for key, value in json.loads(payload).items()}
            if body_store is None:
                enrich_media(item)
            else:
                digest, canonical = item.pop("_body_digest"), item.pop("_story_url")
                item["_body_ref"] = BodyReference(body_store, source_id, stable_id, digest, canonical)  # type: ignore[assignment]
            item.update(
                {"_item_id": stable_id, "_source_id": source_id, "_read": str(read), "_saved": str(saved), "_hidden": str(hidden)}
            )
            items.append(item)
    finally:
        rows.close()
    return items


def set_item_flag(
    connection: sqlite3.Connection, source_id: str, item: dict[str, str], flag: str, value: bool
) -> bool:
    """False rejects missing targets/stale note receipts, including group members."""
    addressed = feed_identity.address_for_action(connection, source_id, item, ITEM_SUMMARY_VERSION)
    command = flag_writes.freeze(source_id, addressed, flag, value, item_id)
    if flag_writes.apply(connection, command) is False:
        return False
    grouped = item.get("_group_items")
    targets = grouped if isinstance(grouped, list) else [item]
    # Group members must reflect a committed transaction, not a partial update
    # that SQLite can still roll back at a later member or at commit time.
    for target in targets:
        target[f"_{flag}"] = "1" if value else "0"
    item[f"_{flag}"] = "1" if value else "0"
    return True
