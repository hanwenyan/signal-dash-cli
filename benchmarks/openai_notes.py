#!/usr/bin/env python3
"""Opt-in official changelog check; metadata report and disposable cache only.

No private config/cache, accounts, inference, scripts, articles or media.
One public export read; --revalidate adds one conditional request.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='make a public documentation request')
    parser.add_argument('--revalidate', action='store_true', help='check the response validators with one more request')
    parser.add_argument('--output', type=Path, help='write only metadata inside a temporary directory')
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required; this check makes public network requests')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    source = next(row for row in dashboard.load_sources(Path(dashboard.__file__).resolve().parents[0]/'dashboard.toml')
                  if row['id'] == 'openai-api')
    requests = []
    payloads = []
    original = dashboard.fetch_source_metadata

    def fetch(row, url, headers=None, response_metadata=None):
        assert url == source['url'], 'changelog check attempted another endpoint'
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
            update = dashboard.refresh_source(source)
            # Independent export inventory: count top-level dated headings,
            # excluding fenced examples rather than trusting the adapter's output.
            headings = 0
            fence = ''
            for line in payloads[0].decode().splitlines():
                if line.startswith(('```', '~~~')):
                    if not fence:
                        fence = line[:3]
                    elif line.startswith(fence):
                        fence = ''
                elif not fence and line.startswith('### '):
                    headings += 1
            assert headings == len(update.items), 'export inventory differs from parsed update count'
            assert len({item['id'] for item in update.items}) == len(update.items)
            assert all(not dashboard.item_images(item) and not item.get('video') for item in update.items)
            prepare_at = time.monotonic()
            dashboard.cache_items(connection, source['id'], update.items, retain_days=30, http_state=update)
            cached = dashboard.cached_items(connection, source['id'])
            fields = ('id', 'title', 'body', 'url', 'published', '_kind')
            assert [tuple(row.get(key, '') for key in fields) for row in cached] == [
                tuple(row.get(key, '') for key in fields) for row in update.items]
            round_trip_ms = (time.monotonic()-prepare_at)*1000
            revalidation = 'not requested'
            unchanged_item_writes = None
            if args.revalidate:
                dashboard.load_source_state(connection, source)
                state = {key: source.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
                second = dashboard.refresh_source(source, state)
                if second.items is None:
                    revalidation = 'HTTP 304' if requests[-1]['not_modified'] else 'unchanged validated snapshot; no HTTP 304'
                    statements = []
                    connection.set_trace_callback(statements.append)
                    try:
                        dashboard.record_source_unchanged(connection, source['id'], second)
                    finally:
                        connection.set_trace_callback(None)
                    unchanged_item_writes = sum(statement.lstrip().upper().startswith(
                        ('INSERT INTO ITEMS ', 'UPDATE ITEMS ', 'DELETE FROM ITEMS ')) for statement in statements)
                    assert unchanged_item_writes == 0
                else:
                    assert second.items == update.items, 'publisher changed between the two finite reads'
                    revalidation = 'same parsed response; server did not return 304'
            result = {'status': 'ok', 'source_id': source['id'], 'checked_at': datetime.now(timezone.utc).isoformat(),
                      'updates': len(update.items), 'publisher_date_headings': headings,
                      'newest_publisher_day': max(item['published'] for item in update.items),
                      'oldest_publisher_day': min(item['published'] for item in update.items),
                      'response_sha256': hashlib.sha256(payloads[0]).hexdigest(),
                      'requests': requests, 'cache_round_trip': 'passed', 'round_trip_ms': round(round_trip_ms,3),
                      'revalidation': revalidation, 'unchanged_item_writes': unchanged_item_writes,
                      'seconds': round(time.monotonic()-started,3)}
    except Exception as error:
        result = {'status': 'failed', 'source_id': source['id'], 'error_type': type(error).__name__,
                  'http_status': getattr(error, 'code', None), 'requests': requests,
                  'seconds': round(time.monotonic()-started,3)}
    finally:
        dashboard.clear_content_caches()
    result['scope'] = ('Finite production public HTTP/parser/in-memory-cache check. No private config/cache, auth or paid calls. '
                       'Does not prove complete upstream announcements, future export stability, native input latency or long-session memory.')
    output = json.dumps(result,indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output,end='')
    return 0 if result['status'] == 'ok' else 1


if __name__ == '__main__':
    sys.exit(main())
