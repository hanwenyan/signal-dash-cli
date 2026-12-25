"""Retain per-item hints independently of the bounded article request cache.

Only incoming, resolved item IDs are probed. Workers freeze title/URL addresses;
the writer never loads or decodes original article JSON. Successful explicit
negative observations, opt-outs and changed bindings do not inherit hints.
"""
from dataclasses import replace
import hashlib
import json
import re

from cache_snapshot import ArticleIdentity
import financial_signals as signals
import queue_store


BATCH = 32
_HEX = re.compile(r'[0-9a-f]{64}\Z')


def valid(identity):
    return (isinstance(identity, ArticleIdentity) and isinstance(identity.url, str)
            and bool(identity.url) and signals.article_url(identity.url) == identity.url
            and isinstance(identity.title_digest, str) and _HEX.fullmatch(identity.title_digest) is not None)


def prepare(item):
    value = item.get('url', '')
    if (item.get('_kind') != 'feed' or not isinstance(value, str)
            or not value.startswith(('https://mistral.ai/news/', 'https://cohere.com/blog/'))):
        return None
    url = signals.article_url(value)
    if not url or signals.article_no_match(item):
        return None
    return ArticleIdentity(url, signals.article_identity(item))


def _small_field(name, limit):
    field = "json_extract(summary, '$." + name + "')"
    return ("CASE WHEN json_valid(summary) THEN CASE WHEN json_type(summary, '$." + name + "')='text' "
            f'AND length({field})<={limit} THEN {field} END END')


def retain(connection, prepared):
    candidates = [(index, row) for index, row in enumerate(prepared.rows) if row.article is not None]
    if not candidates:
        return prepared, {}
    rows, retained = list(prepared.rows), {}
    for start in range(0, len(candidates), BATCH):
        batch = candidates[start:start + BATCH]
        if any(not valid(row.article) for _, row in batch):
            raise ValueError('invalid article observation identity')
        cursor = connection.execute(
            f"SELECT item_id,{_small_field('_finance_article',4096)},{_small_field('url',2048)} "
            f"FROM items WHERE source_id=? AND item_id IN ({','.join('?' for _ in batch)}) "
            'AND summary_version=?',
            (prepared.source_id, *(row.identity for _, row in batch), prepared.summary_version))
        try:
            previous = {item_id: (raw, url) for item_id, raw, url in cursor}
        finally:
            cursor.close()
        for index, row in batch:
            old = previous.get(row.identity)
            if old is None or old[1] != row.article.url:
                continue
            raw, _ = old
            claim = signals.article_claim(raw, row.article.url, row.article.title_digest)
            if not claim or not claim['label']:
                continue
            current = json.loads(row.summary).get('_finance_article', '')
            if current == raw:
                continue
            incoming = signals.article_claim(current, row.article.url, row.article.title_digest)
            if incoming and incoming['label'] != claim['label']:
                continue
            label = signals.ARTICLE_VERSION + ':' + claim['label']
            # SQLite modifies metadata only here; the original/body stays out
            # of Python. The normal upsert patches its JSON inside SQLite.
            cursor = connection.execute("SELECT json_set(?, '$._finance_article', ?)", (row.summary, raw))
            try:
                summary = cursor.fetchone()[0]
            finally:
                cursor.close()
            projection = list(row.projection)
            projection[queue_store.PROJECTION_NAMES.index('queue_finance')] = label
            projection[queue_store.PROJECTION_NAMES.index('queue_digest')] = hashlib.sha256(summary.encode()).hexdigest()
            rows[index] = row._replace(summary=summary, projection=tuple(projection))
            retained[index] = raw
    return replace(prepared, rows=tuple(rows)), retained
