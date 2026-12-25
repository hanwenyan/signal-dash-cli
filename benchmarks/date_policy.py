#!/usr/bin/env python3
"""Finite timezone/migration probe using generated records and disposable caches.

Compare against an explicitly supplied public predecessor checkout. No user
configuration, original cache, accounts, network or media is accessed. Migration
and warm-query timings are separate; neither measures native terminal latency.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from unittest import mock

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument('--before', type=Path)
parser.add_argument('--mode', choices=('compare', 'seed', 'upgrade', 'labels'), default='compare')
parser.add_argument('--cache', type=Path)
parser.add_argument('--count', type=int, default=5000)
parser.add_argument('--output', type=Path)
args = parser.parse_args()
if not 29 <= args.count <= 50000:
    parser.error('use 29..50000 generated records')
if args.mode == 'compare' and not args.before:
    parser.error('compare requires an explicit public predecessor --before')
if args.mode in {'seed', 'upgrade'} and not args.cache:
    parser.error('seed/upgrade require an explicit disposable --cache')
sys.path.insert(0, str(args.repo.resolve()))
import dashboard
from item_store import BodyStore

NOW = datetime(2026, 10, 11, 16, tzinfo=timezone.utc).timestamp()
DATES = ('2026-10-09', '2026-10-10', '2026-10-11', '2026-10-10T16:00:00Z',
         '2026-10-10T15:00:00', '2026-10-11T15:00:00Z', '', '2026-10-11T08:00:00-07:00')
SOURCES = [{'id': f'fixture-{number}', 'title': f'Fixture {number}', 'type': 'rss'} for number in range(29)]


def original_signature(connection):
    digest = hashlib.sha256()
    with contextlib.closing(connection.execute(
            'SELECT source_id,item_id,position,data,read,saved,hidden,updated_at FROM items ORDER BY source_id,item_id')) as cursor:
        for row in cursor:
            digest.update(repr(row).encode())
    return digest.hexdigest()


def source_signature(connection):
    return hashlib.sha256(repr(connection.execute('SELECT source_id,refreshed_at,error,checked_at,newest_at,item_count,'
        'request_key,etag,last_modified,content_at,attempt_key,failures,feed_digest FROM source_state ORDER BY source_id').fetchall()).encode()).hexdigest()


def labels():
    time.tzset()
    now = datetime(2026, 10, 11, tzinfo=timezone.utc)
    values = ['2026-10-10', '2026-10-10T16:00:00', '2026-10-10T09:00:00-07:00']
    return [(value, dashboard.timestamp_seconds(value), dashboard.relative_timestamp(value, now)) for value in values]


def seed():
    if args.cache.exists():
        raise ValueError('Refusing to replace an existing cache; use a new disposable path')
    with contextlib.closing(dashboard.open_cache(args.cache)) as connection, \
         mock.patch.object(dashboard.time, 'time', return_value=NOW), \
         mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
        for source_number, source in enumerate(SOURCES):
            items = []
            for number in range(source_number, args.count, len(SOURCES)):
                body = f'OWN_{number}_START ' + 'Generated context. ' * (80000 if number in (0, args.count - 1) else 32) + f' OWN_{number}_COMPLETE_END'
                items.append({'title': f'Story {number}', 'body': body, 'published': DATES[number % len(DATES)],
                              'url': f'https://fixture.invalid/{number}'})
            dashboard.cache_items(connection, source['id'], items, retain_days=30)
        with connection:
            connection.execute('UPDATE items SET read=(rowid%3=0),saved=(rowid%11=0),hidden=(rowid%17=0)')
        with contextlib.closing(BodyStore(connection)) as bodies, \
             contextlib.closing(dashboard.make_queue_store(connection, SOURCES, bodies)) as store:
            store.tick(NOW)
            rows = store.rows(view='today')
            today = len(rows)
            membership = hashlib.sha256(repr([row['title'] for row in rows]).encode()).hexdigest()
        connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        return {'records': args.count, 'today_before': today, 'today_membership_sha256': membership,
                'originals_sha256': original_signature(connection),
                'source_state_sha256': source_signature(connection)}


def upgrade():
    with contextlib.closing(dashboard.sqlite3.connect(args.cache)) as existing:
        before = original_signature(existing), source_signature(existing)
        used_before = (existing.execute('PRAGMA page_count').fetchone()[0] -
                       existing.execute('PRAGMA freelist_count').fetchone()[0]) * existing.execute('PRAGMA page_size').fetchone()[0]
    disk_before = args.cache.stat().st_size
    started = time.perf_counter()
    with contextlib.closing(dashboard.open_cache(args.cache)) as connection:
        schema_ms = (time.perf_counter() - started) * 1000
        def deny_body(action, table, field, *_):
            return dashboard.sqlite3.SQLITE_DENY if action == dashboard.sqlite3.SQLITE_READ and table == 'items' and field == 'data' else dashboard.sqlite3.SQLITE_OK
        gc.collect()
        tracemalloc.start()
        connection.set_authorizer(deny_body)
        started = time.perf_counter()
        for source in SOURCES:
            dashboard.ensure_item_summaries(connection, source['id'])
        projection_ms = (time.perf_counter() - started) * 1000
        _, migration_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        connection.set_authorizer(None)
        assert before == (original_signature(connection), source_signature(connection))
        count = connection.execute('SELECT COUNT(*) FROM items WHERE queue_version=?',
                                   (dashboard.queue_store.PROJECTION_VERSION,)).fetchone()[0]
        assert count == args.count
        changes = connection.total_changes
        for source in SOURCES:
            dashboard.ensure_item_summaries(connection, source['id'])
            dashboard.load_source_state(connection, source)
        assert connection.total_changes == changes
        assert all(source['_date_available'] == '' for source in SOURCES)
        with contextlib.closing(BodyStore(connection)) as bodies, \
             contextlib.closing(dashboard.make_queue_store(connection, SOURCES, bodies)) as store:
            store.tick(NOW)
            started = time.perf_counter()
            store.counts()
            cold_counts_ms = (time.perf_counter() - started) * 1000
            rows = store.rows(view='today')
            today_count = len(rows)
            membership = hashlib.sha256(repr([row['title'] for row in rows]).encode()).hexdigest()
            rows[0]
            observations = []
            for _ in range(20):
                started = time.perf_counter()
                rows[0], len(rows), store.counts()
                observations.append((time.perf_counter() - started) * 1000)
            clock = []
            for number in range(1, 6):
                started = time.perf_counter()
                store.tick(NOW + number * 60)
                store.counts()
                clock.append((time.perf_counter() - started) * 1000)
            body_reads = bodies.cache_stats()['misses']
            assert body_reads == 0
            for number in (0, args.count - 1):
                source = SOURCES[number % len(SOURCES)]
                item = next(row for row in store.rows(source_id=source['id'], raw=True) if row['title'] == f'Story {number}')
                assert dashboard.item_body(item).endswith(f'OWN_{number}_COMPLETE_END')
        connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        result = {'records': count, 'schema_migration_ms': schema_ms, 'metadata_projection_ms': projection_ms,
                  'metadata_migration_python_peak_bytes': migration_peak, 'cold_counts_ms': cold_counts_ms,
                  'warm_page_count_median_ms': statistics.median(observations), 'clock_samples_ms': clock,
                  'today_after': today_count, 'today_membership_sha256': membership,
                  'migration_original_body_reads': 0, 'warm_original_body_reads': body_reads,
                  'first_last_complete_bodies': 'passed', 'originals_sha256': before[0], 'source_state_sha256': before[1],
                  'repeat_upgrade_row_changes': 0, 'legacy_last_fetch_precision': 'unknown until full refresh',
                  'database_file_growth_bytes': args.cache.stat().st_size - disk_before,
                  'logical_used_page_growth_bytes': (connection.execute('PRAGMA page_count').fetchone()[0] -
                      connection.execute('PRAGMA freelist_count').fetchone()[0]) * connection.execute('PRAGMA page_size').fetchone()[0] - used_before}
    dashboard.clear_content_caches()
    return result


def compare():
    def child(mode, repo, zone, cache=None):
        command = [sys.executable, str(Path(__file__).resolve()), '--mode', mode, '--repo', str(repo), '--count', str(args.count)]
        if cache is not None:
            command.extend(('--cache', str(cache)))
        result = subprocess.run(command, env={**os.environ, 'TZ': zone}, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    zones = ('UTC', 'America/Los_Angeles', 'Asia/Tokyo', 'Pacific/Auckland')
    before_labels = {zone: child('labels', args.before, zone) for zone in zones}
    after_labels = {zone: child('labels', args.repo, zone) for zone in zones}
    assert len({json.dumps(values) for values in after_labels.values()}) == 1
    assert before_labels['America/Los_Angeles'][0][2] == '17h'
    assert after_labels['America/Los_Angeles'][0][2] == '1d'
    with tempfile.TemporaryDirectory(prefix='signal-dash-date-probe-') as directory:
        cache = Path(directory) / 'generated.sqlite3'
        seeded = child('seed', args.before, 'America/Los_Angeles', cache)
        upgraded = child('upgrade', args.repo, 'Asia/Tokyo', cache)
    assert seeded['originals_sha256'] == upgraded['originals_sha256']
    assert seeded['source_state_sha256'] == upgraded['source_state_sha256']
    assert seeded['today_membership_sha256'] != upgraded['today_membership_sha256'], 'Count parity alone cannot prove correct membership'
    return {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
            'before_labels': before_labels, 'after_labels': after_labels, 'baseline': seeded, 'upgrade': upgraded,
            'scope': 'Generated archives and exact public predecessor; no original cache/config/accounts/network/media. '
                     'Finite timings and Python allocation peak, not native Ghostty latency, process RSS or long-session leak proof.'}


report = {'labels': labels, 'seed': seed, 'upgrade': upgrade, 'compare': compare}[args.mode]()
if args.output:
    args.output.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
