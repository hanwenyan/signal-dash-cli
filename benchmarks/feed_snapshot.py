#!/usr/bin/env python3
"""Finite complete-feed/identical-response probe with disposable archives.

No config, private cache, accounts, live services, linked pages or media are
accessed. Unprofiled timing and Python traced allocation are measured separately.
"""

import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import rss_sources


def fixture(count):
    return ('<rss><channel>' + ''.join(
        f'<item><title>Release {index:04}</title><link>https://fixture.invalid/release/{index}</link>'
        f'<pubDate>{datetime.fromtimestamp(1791676800 + index * 60, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>'
        f'<description>OWN_BODY_{index:04}_COMPLETE_END</description></item>' for index in range(count)
    ) + '</channel></rss>').encode()


def rows_digest(connection):
    digest = hashlib.sha256()
    for row in connection.execute('SELECT * FROM items ORDER BY item_id'):
        digest.update(repr(row).encode())
    return digest.hexdigest()


def measure(count, repetitions):
    payload, clock = fixture(count), [1000]
    source = {'id': 'feed', 'title': 'Release fixture', 'type': 'rss', 'url': 'https://fixture.invalid/feed'}
    calls, parse_times, health_times, row_writes = [], [], [], []
    with tempfile.TemporaryDirectory(prefix='signal-dash-feed-probe-') as directory, \
            contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
            mock.patch.object(dashboard.time, 'time', side_effect=lambda: clock[0]):
        current_payload = payload

        def fetch(url, *, response_metadata=None, **options):
            assert url == source['url']
            calls.append(len(current_payload))
            # A server that returns full content, with no reusable validators.
            return current_payload

        def state():
            dashboard.load_source_state(connection, source)
            return {field: source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}

        with mock.patch.object(dashboard, 'fetch_url', side_effect=fetch), \
                mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media access')), \
                mock.patch.object(dashboard, 'materialize_video_thumbnail', side_effect=AssertionError('media access')):
            start = time.perf_counter()
            first = dashboard.refresh_source(source)
            first_parse_ms = (time.perf_counter() - start) * 1000
            assert len(first.items) == count
            start = time.perf_counter()
            dashboard.cache_items(connection, 'feed', first.items, retain_days=30, http_state=first)
            first_commit_ms = (time.perf_counter() - start) * 1000
            dashboard.set_item_flag(connection, 'feed', first.items[0], 'saved', True)
            initial_digest = rows_digest(connection)
            del first
            for index in range(repetitions):
                clock[0] += 300
                current_payload = payload.replace(b'<channel>', f'<channel><lastBuildDate>{index}</lastBuildDate>'.encode())
                metadata = state()
                start = time.perf_counter()
                update = dashboard.refresh_source(source, metadata)
                parse_times.append((time.perf_counter() - start) * 1000)
                assert update.items is None and len(update.feed_digest) == 64
                before = connection.total_changes
                start = time.perf_counter()
                dashboard.record_source_unchanged(connection, 'feed', update)
                health_times.append((time.perf_counter() - start) * 1000)
                assert connection.total_changes - before == 1  # source health only.
                row_writes.append(connection.total_changes - before - 1)
            assert rows_digest(connection) == initial_digest
            gc.collect()
            tracemalloc.start()
            update = dashboard.refresh_source(source, state())
            traced_current, traced_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert update.items is None
            clock[0] += 300
            current_payload = payload.replace(f'OWN_BODY_{count-1:04}_COMPLETE_END'.encode(), b'CHANGED_LAST_RELEASE_OWN_END')
            update = dashboard.refresh_source(source, state())
            assert len(update.items) == count and update.items[-1]['body'] == 'CHANGED_LAST_RELEASE_OWN_END'
            dashboard.cache_items(connection, 'feed', update.items, retain_days=30, http_state=update)
            assert rows_digest(connection) != initial_digest
            assert connection.execute('SELECT COUNT(*) FROM items').fetchone()[0] == count
            saved = connection.execute('SELECT data FROM items WHERE saved=1').fetchone()
            assert json.loads(saved[0])['body'] == 'OWN_BODY_0000_COMPLETE_END'
            result = {'entries': count, 'payload_bytes': len(payload), 'initial_parse_digest_ms': first_parse_ms,
                      'initial_commit_ms': first_commit_ms, 'identical_full_parse_digest_median_ms': statistics.median(parse_times),
                      'identical_health_commit_median_ms': statistics.median(health_times), 'identical_item_row_writes': row_writes,
                      'unchanged_row_hash': initial_digest, 'complete_changed_tail_and_saved_flag': 'passed',
                      'traced_identical_current_bytes': traced_current, 'traced_identical_peak_bytes': traced_peak,
                      'full_response_requests': len(calls), 'database_bytes': (Path(directory)/'fixture.sqlite3').stat().st_size}
    dashboard.clear_content_caches()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--counts', nargs='+', type=int, default=[50, 120, 1287, 5000])
    parser.add_argument('--repetitions', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.repetitions <= 20 or any(not 2 <= count <= rss_sources.MAX_FEED_ITEMS for count in args.counts):
        parser.error(f'counts must be 2..{rss_sources.MAX_FEED_ITEMS}; repetitions must be 1..20')
    print(json.dumps({'python': sys.version.split()[0], 'scope': 'Finite warm generated short-body samples. '
                      'Background parse/digest and UI health commit are separate; allocation is Python traced, '
                      'not RSS, native Ghostty latency or long-session leak proof. No network bytes are saved by a fingerprint.',
                      'fixtures': [measure(count, args.repetitions) for count in args.counts]}, indent=2))


if __name__ == '__main__':
    main()
