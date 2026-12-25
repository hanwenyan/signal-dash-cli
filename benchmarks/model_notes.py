#!/usr/bin/env python3
"""Opt-in public model/API notes check; no private config, cache or accounts.

One GET per selected provider; --revalidate permits one more conditional GET.
Checks an independent publisher-heading inventory, own cache round trips and
unchanged item-write behavior. No scripts, linked pages, images or inference.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import tempfile
import time
from unittest import mock
from urllib.parse import urljoin
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from source_transport import SourceTransport


class Inventory(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth, self.scope, self.roots, self.dates = 0, None, 0, 0
        self.anchors = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'div':
            self.depth += 1
            if 'theme-doc-markdown' in attrs.get('class', '').split():
                self.scope = self.depth
                self.roots += 1
        if self.scope is not None:
            if tag == 'h3':
                self.anchors.append(attrs.get('id', ''))
            elif tag == 'h2':
                self.dates += 1

    def handle_endtag(self, tag):
        if tag == 'div':
            if self.depth == self.scope:
                self.scope = None
            self.depth -= 1


def model_inventory(payload):
    """Independent Card/date inventory, ignoring literal fenced examples."""
    class Cards(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows = []
        def handle_starttag(self, tag, attrs):
            if tag == 'card':
                attrs = dict(attrs)
                self.rows.append((attrs['title'], urljoin('https://platform.minimax.io', attrs['href'])))
    visible, fence, dates = [], '', 0
    for raw in payload.decode('utf-8').splitlines():
        line = raw.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + '{' + str(len(fence)) + r',}\s*', line):
                fence = ''
        elif match := re.fullmatch(r'(`{3,}|~{3,})([^\r\n]*)', line):
            fence = match[1]
        else:
            visible.append(raw)
            dates += line.startswith('#### ')
    assert not fence
    parser = Cards()
    parser.feed('\n'.join(visible))
    parser.close()
    return parser.rows, dates


def inventory(provider, payload):
    if provider == 'minimax-models':
        rows, dates = model_inventory(payload)
        return len(rows), dates, []
    if provider == 'cohere-api':
        root = ET.fromstring(payload)
        channels = root.findall('channel')
        assert root.tag == 'rss' and len(channels) == 1
        entries = channels[0].findall('item')
        assert len(entries) == sum(node.tag == 'item' for node in root.iter())
        links = {entry.findtext('link') for entry in entries}
        assert all(links) and all(entry.findtext('guid') == entry.findtext('link') for entry in entries)
        # The feed repeats a historical link; the adapter checks equal content
        # before coalescing it. Count unique publisher permalinks independently.
        return len(links), len(entries), sorted(links)
    if provider == 'claude-api':
        root = ET.fromstring(payload)
        channels = root.findall('channel')
        assert root.tag == 'rss' and len(channels) == 1
        entries = channels[0].findall('item')
        assert len(entries) == sum(node.tag == 'item' for node in root.iter())
        anchors = [entry.findtext('link').rsplit('#', 1)[-1] for entry in entries]
        assert all(anchors) and len(set(anchors)) == len(anchors)
        return len(entries), len(entries), anchors
    text = payload.decode('utf-8')
    if provider == 'deepseek-api':
        parser = Inventory()
        parser.feed(text)
        parser.close()
        assert parser.roots == 1 and parser.scope is None
        assert all(parser.anchors) and len(set(parser.anchors)) == len(parser.anchors)
        return len(parser.anchors), parser.dates, parser.anchors
    dates, fence = [], ''
    for line in text.splitlines():
        if line.startswith(('```', '~~~')):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = ''
        elif not fence and re.fullmatch(r'## \d{4}-\d{2}-\d{2}', line):
            dates.append(line[3:])
    assert not fence and len(set(dates)) == len(dates)
    return len(dates), len(dates), []


def probe(source, revalidate):
    requests, payloads = [], []
    original = dashboard.fetch_source_metadata

    def fetch(row, url, headers=None, response_metadata=None):
        assert url == source['url'] and row['id'] == source['id'], 'attempted another endpoint'
        entry = {'conditional': bool(headers), 'decoded_bytes': 0, 'not_modified': False}
        requests.append(entry)
        try:
            payload = original(row, url, headers, response_metadata)
        except dashboard.SourceNotModified:
            entry['not_modified'] = True
            raise
        entry['decoded_bytes'] = len(payload)
        payloads.append(payload)
        return payload

    started = time.monotonic()
    try:
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                mock.patch.object(dashboard, 'fetch_source_metadata', side_effect=fetch):
            first = dashboard.refresh_source(source)
            assert first.items is not None and first.feed_digest
            headings, days, anchors = inventory(source['provider'], payloads[0])
            assert headings == len(first.items), 'publisher inventory differs from adapter output'
            if anchors:
                assert set(anchors) == {item['url'].rsplit('#', 1)[-1] for item in first.items}
            if source['provider'] == 'minimax-models':
                raw, _ = model_inventory(payloads[0])
                assert [(title[:180], url) for title, url in raw] == [(item['title'], item['url']) for item in first.items]
            assert all(not dashboard.item_images(item) and not item.get('video') for item in first.items)
            assert len({item['id'] for item in first.items}) == len(first.items)
            prepared_at = time.monotonic()
            dashboard.cache_items(connection, source['id'], first.items, 30, http_state=first)
            rows = dashboard.cached_items(connection, source['id'])
            fields = ('id', 'title', 'body', 'url', 'published', '_kind', '_date_basis', '_release_period', '_release_scope')
            assert [tuple(row.get(key, '') for key in fields) for row in rows] == [
                tuple(row.get(key, '') for key in fields) for row in first.items]
            round_trip_ms = (time.monotonic()-prepared_at)*1000
            revalidation, item_writes = 'not requested', None
            if revalidate:
                dashboard.load_source_state(connection, source)
                state = {key: source.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
                second = dashboard.refresh_source(source, state)
                assert second.items is None, 'unchanged publisher response did not reuse the snapshot'
                revalidation = 'HTTP 304' if requests[-1]['not_modified'] else 'identical validated snapshot; no HTTP 304'
                statements = []
                connection.set_trace_callback(statements.append)
                try:
                    dashboard.record_source_unchanged(connection, source['id'], second)
                finally:
                    connection.set_trace_callback(None)
                item_writes = sum(sql.lstrip().upper().startswith(('INSERT INTO ITEMS ', 'UPDATE ITEMS ', 'DELETE FROM ITEMS '))
                                  for sql in statements)
                assert item_writes == 0
            dated = [item['published'] for item in first.items if item['published']]
            result = {'status':'ok', 'source_id':source['id'], 'updates':len(first.items),
                      'publisher_card_inventory':headings, 'publisher_date_sections':days,
                      'newest_publisher_day':max(dated, default=''),
                      'oldest_publisher_day':min(dated, default=''),
                      'month_only_updates':sum(item.get('_date_basis') == 'publisher month' for item in first.items),
                      'response_sha256':hashlib.sha256(payloads[0]).hexdigest(), 'requests':requests,
                      'cache_round_trip':'passed', 'round_trip_ms':round(round_trip_ms,3),
                      'revalidation':revalidation, 'unchanged_item_writes':item_writes,
                      'seconds':round(time.monotonic()-started,3)}
    except Exception as error:
        result = {'status':'failed', 'source_id':source['id'], 'error_type':type(error).__name__,
                  'http_status':getattr(error, 'code', None), 'requests':requests,
                  'seconds':round(time.monotonic()-started,3)}
    finally:
        dashboard.clear_content_caches()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--revalidate', action='store_true')
    parser.add_argument('--providers', nargs='+', choices=('mistral-api', 'deepseek-api', 'claude-api', 'cohere-api', 'minimax-models'),
                        default=['mistral-api', 'deepseek-api'])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required; this check makes public network requests')
    if len(set(args.providers)) != len(args.providers):
        parser.error('each provider may be checked only once')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    sources = {source['id']:source for source in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
    transport = SourceTransport()
    try:
        with transport.activate():
            checked = [probe(sources[provider], args.revalidate) for provider in args.providers]
    finally:
        transport.close()
    result = {'checked_at':datetime.now(timezone.utc).isoformat(), 'python':sys.version.split()[0],
              'sqlite':dashboard.sqlite3.sqlite_version, 'sources':checked,
              'scope':'Finite public HTTP/parser/disposable in-memory cache checks. No private config/cache, auth, paid calls, '
                      'scripts, articles or media. Not complete upstream coverage, continued availability, native latency or hours-long memory.'}
    output = json.dumps(result, indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output, end='')
    return 0 if all(row['status'] == 'ok' for row in result['sources']) else 1


if __name__ == '__main__':
    sys.exit(main())
