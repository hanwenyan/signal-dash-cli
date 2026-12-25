"""Bounded, optional official-article hints, prepared by source workers only.

The source-state cache stores labels/check times, never fetched HTML or text.
This first supported set covers the two demonstrated indirect-title omissions.
It is not a generic crawler, an LLM classifier or financial-event verification.
"""
from html.parser import HTMLParser
import hashlib
import json
import math
import re
import time

import financial_signals
import source_transport

MAX_REQUESTS = 2
MAX_HTML_BYTES = 512 * 1024
MAX_TEXT_CHARS = 4000
MAX_CACHE_ENTRIES = 64
MAX_CACHE_BYTES = 64 * 1024
REQUEST_SECONDS = 2.0
REFRESH_SECONDS = 4.0
CACHE_SECONDS = 7 * 24 * 60 * 60
FAILURE_SECONDS = 6 * 60 * 60
_VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
_SKIP = frozenset('aside nav footer script style noscript template svg'.split())


def enabled(source):
    if (source.get('group', '').casefold() != 'ai labs & apis'
            or source.get('financial_articles', 'True') in ('False', False)):
        return False
    return ((source.get('type') == 'rss' and source.get('url') == 'https://mistral.ai/rss.xml')
            or (source.get('type') == 'index' and source.get('provider') == 'cohere-blog'
                and source.get('url') == 'https://cohere.com/blog'))


class ArticleText(HTMLParser):
    """Only the first article's lead; never navigation or related-story copy."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.parts = []
        self.size = 0
        self.article = False
        self.done = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if len(self.stack) >= 128:
            raise ValueError('article markup exceeds its nesting limit')
        inherited = self.stack[-1][1] if self.stack else False
        attributes = dict(attrs)
        role = attributes.get('role', '') or ''
        kind = ' '.join((attributes.get('class', '') or '', attributes.get('id', '') or '')).casefold()
        skip = inherited or tag in _SKIP or role in {'navigation', 'complementary'} or bool(
            re.search(r'(^|[\s_-])(related|recommended|newsletter)([\s_-]|$)', kind))
        if tag == 'article' and not self.article:
            self.article = True
        if tag not in _VOID:
            self.stack.append((tag, skip))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.done:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                if tag == 'article' and self.article:
                    self.done = True
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.done or not self.article or (self.stack and self.stack[-1][1]):
            return
        value = ' '.join(data.split())
        if value:
            self.parts.append(value[:MAX_TEXT_CHARS - self.size])
            self.size += len(self.parts[-1]) + 1
            if self.size >= MAX_TEXT_CHARS:
                self.done = True


def classify(payload, check=lambda: None):
    if not isinstance(payload, bytes) or len(payload) > MAX_HTML_BYTES:
        raise ValueError('article exceeds its byte limit')
    text = payload.decode('utf-8-sig')
    parser = ArticleText()
    for offset in range(0, len(text), 16384):
        check()
        parser.feed(text[offset:offset + 16384])
        if parser.done:
            break
    parser.close()
    if not parser.article or not parser.parts:
        raise ValueError('official page supplies no readable article')
    lead = ' '.join(parser.parts)
    match = financial_signals.headline_match(lead)
    if not match and re.search(r'\b(business combination|combine (?:our|their|the) businesses|merger agreement|to merge|merging with)\b', lead, re.I):
        match = 'acquisition'
    return match


def _fresh(entry, now):
    return 0 <= now - entry['checked'] < (CACHE_SECONDS if entry['ok'] else FAILURE_SECONDS)


def _finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _read(raw, now, *, keep_expired=False):
    if not isinstance(raw, str) or len(raw) > MAX_CACHE_BYTES:
        return {}, ''
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return {}, ''
    if (not isinstance(value, dict) or value.get('version') != financial_signals.ARTICLE_VERSION
            or not isinstance(value.get('entries'), list) or len(value['entries']) > MAX_CACHE_ENTRIES):
        return {}, ''
    result = {}
    for entry in value['entries']:
        if not isinstance(entry, dict) or set(entry).difference({'observed'}) != {'url', 'title', 'label', 'checked', 'ok'}:
            continue
        url, title, label, checked, ok = (entry[key] for key in ('url', 'title', 'label', 'checked', 'ok'))
        if (not isinstance(url, str) or financial_signals.article_url(url) != url
                or not isinstance(title, str) or not re.fullmatch(r'[0-9a-f]{64}', title)
                or not isinstance(label, str) or label not in financial_signals.LABELS | {''}
                or type(ok) is not bool or not _finite_number(checked)
                or now < checked):
            continue
        if 'observed' in entry and (not _finite_number(entry['observed']) or not 0 < entry['observed'] <= checked):
            continue
        if not keep_expired and not _fresh(entry, now):
            continue
        result[url, title] = entry
    cursor = value.get('cursor', '')
    cursor = cursor if isinstance(cursor, str) and re.fullmatch(r'[0-9a-f]{64}', cursor) else ''
    return result, cursor


def _load(raw, now, *, keep_expired=False):
    return _read(raw, now, keep_expired=keep_expired)[0]


def _dump(cache, *, cursor=''):
    entries = sorted(cache.values(), key=lambda entry: entry['checked'], reverse=True)[:MAX_CACHE_ENTRIES]
    # Bound encoded bytes as well as entry count (URLs can be long).
    while True:
        document = {'version': financial_signals.ARTICLE_VERSION, 'entries': entries}
        if cursor:
            document['cursor'] = cursor
        result = json.dumps(document,
                            ensure_ascii=True, separators=(',', ':'))
        if len(result) <= MAX_CACHE_BYTES:
            return result
        entries.pop()


def health(source, now):
    """Read-only bounded-check diagnostics, not a source-coverage estimate."""
    if not enabled({**source, 'financial_articles': 'True'}):
        return None
    if not enabled(source):
        return ('Extra financial checks: off.',
                ('Feed headlines still load; manual refresh does not enable extra article checks.',))
    # Infinite observation time admits valid stored timestamps for inspection,
    # including times ahead of this clock. Never call them fresh or due.
    entries = tuple(_load(source.get('_finance_articles', ''), math.inf, keep_expired=True).values())
    unavailable = sum(not entry['ok'] for entry in entries)
    timing = _finite_number(now) and now > 0
    ahead = timing and any(entry['checked'] > now for entry in entries)
    if not timing or ahead:
        summary = 'Extra financial checks: timing unknown.'
        schedule = 'Check the clock; stored article-check times cannot establish a retry schedule.'
    elif not entries:
        summary = 'Extra financial checks: no usable stored results.'
        schedule = 'Article recheck schedule: not recorded.'
    else:
        summary = (f'Extra financial checks: {unavailable} unavailable.' if unavailable
                   else f'Extra financial checks: {len(entries)} stored results.')
        due = sum(not _fresh(entry, now) for entry in entries)
        schedule = f'Rechecks due in the stored cache: {due}.'
    return summary, (schedule,
        f'Counts cover at most {MAX_CACHE_ENTRIES} stored checks, not every post or retained item hint.',
        f'Manual refresh keeps the {MAX_REQUESTS}-page cap and {FAILURE_SECONDS // 3600}-hour failure retry delay.',
        'Failed or skipped rechecks keep existing matching post hints.')


def fetch_article(url, seconds):
    if not url or financial_signals.article_url(url) != url:
        raise ValueError('unsupported official article URL')
    options = {'max_bytes': MAX_HTML_BYTES, 'allow_redirects': False,
               'headers': {'Accept': 'text/html'}}
    if transport := source_transport.current():
        return transport.fetch(url, timeout=seconds, **options)
    transport = source_transport.SourceTransport(timeout=seconds)
    try:
        return transport.fetch(url, **options)
    finally:
        transport.close()


def enrich(source, items, raw_cache='', *, fetch=None, now=None, clock=time.monotonic):
    """Annotate only owned source records; optional failures never reject them."""
    if not enabled(source):
        return ''
    fetch = fetch_article if fetch is None else fetch
    now = time.time() if now is None else now
    # Retain bounded expired check metadata for scheduling, not as a fresh
    # classification. Otherwise two bad URLs can monopolize every six-hour
    # refresh when their retry TTL expires at exactly the polling interval.
    cache, cursor = _read(raw_cache, now, keep_expired=True)
    deadline, requests = clock() + REFRESH_SECONDS, 0
    transport = source_transport.current()
    check = transport.check if transport else lambda: None
    candidates = []
    for item in items:
        check()
        item.pop('_finance_article', None)
        item.pop('_finance_no_match', None)
        if financial_signals.headline_match(item.get('title', '')):
            continue
        url = financial_signals.article_url(item.get('url', ''))
        if not url or not ((source['type'] == 'rss' and url.startswith('https://mistral.ai/'))
                           or (source['type'] == 'index' and url.startswith('https://cohere.com/'))):
            continue
        identity = financial_signals.article_identity(item)
        key = url, identity
        address = hashlib.sha256((url + '\0' + identity).encode()).hexdigest()
        candidates.append((item, url, identity, key, address))
    # Cache eviction is not evidence that a page was never checked. One fast
    # slot still prefers the first uncached publisher item; the remaining slot
    # advances independently through the complete current snapshot.
    if cursor:
        # Stable addresses, not mutable card positions. A removed cursor still
        # has a well-defined successor; publisher reordering cannot reset us.
        ordered = sorted(candidates, key=lambda candidate: candidate[4])
        position = next((index for index, row in enumerate(ordered) if row[4] > cursor), 0)
        circular = ordered[position:] + ordered[:position]
        fair = sorted(circular, key=lambda candidate: candidate[3] in cache)
    else:
        fair = sorted(candidates, key=lambda candidate: candidate[3] in cache)
    exhausted = False

    def attempt(candidate):
        nonlocal requests, exhausted
        _, url, identity, key, _ = candidate
        check()
        entry = cache.get(key)
        if entry is not None and _fresh(entry, now):
            return False
        if exhausted or requests >= MAX_REQUESTS:
            return False
        remaining = deadline - clock()
        if remaining <= .05:
            exhausted = True
            return False
        requests += 1
        try:
            payload = fetch(url, min(REQUEST_SECONDS, remaining))
            check()
            if clock() >= deadline:
                exhausted = True
                raise TimeoutError('financial article budget exhausted')
            label = classify(payload, check)
            observed = entry.get('observed', entry['checked']) if entry and entry['label'] == label else now
            entry = {'url': url, 'title': identity, 'label': label, 'checked': now, 'ok': True}
            if label and observed > 0:
                entry['observed'] = observed
        except source_transport.SourceCancelled:
            raise
        except (OSError, RuntimeError, ValueError):
            # Unavailable is not a successful negative; keep the exact prior
            # hint, without retaining errors, downloaded HTML or article text.
            entry = {**(entry or {}), 'url': url, 'title': identity, 'label': entry['label'] if entry else '',
                     'checked': now, 'ok': False}
        cache[key] = entry
        return True

    if MAX_REQUESTS > 1:
        urgent = next((candidate for candidate in candidates if candidate[3] not in cache), None)
        if urgent is not None:
            attempt(urgent)
    for candidate in fair:
        if exhausted or requests >= MAX_REQUESTS:
            break
        if attempt(candidate):
            cursor = candidate[4]
    # Annotate every item, including cached hits after the request cap. Fetch
    # order never changes publisher order, original content or item identity.
    for item, url, identity, key, _ in candidates:
        check()
        entry = cache.get(key)
        fresh = entry is not None and _fresh(entry, now)
        # Expiry schedules a recheck; a request/time budget must not erase a
        # known hint either. A successful negative classification replaces it.
        if entry is not None and entry['label']:
            claim = {'version': financial_signals.ARTICLE_VERSION, 'url': url, 'title': identity, 'label': entry['label']}
            if 'observed' in entry:
                claim['observed'] = entry['observed']
            item['_finance_article'] = json.dumps(claim, separators=(',', ':'))
        elif fresh and entry is not None and entry['ok']:
            # A successful negative is different from an unavailable check.
            # The cache writer may otherwise retain this item's prior hint.
            item['_finance_no_match'] = json.dumps({'version': financial_signals.ARTICLE_VERSION,
                'url': url, 'title': identity, 'label': ''}, separators=(',', ':'))
    return _dump(cache, cursor=cursor)
