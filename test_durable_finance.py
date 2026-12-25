"""Known per-item observations survive loss of the bounded request cache."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import cache_jobs
from cache_snapshot import ArticleIdentity
import dashboard
import financial_articles as articles
import financial_observations as observations
import financial_signals as signals
from item_store import BodyStore
import queue_store
from test_financial_articles import ACQUISITION, COHERE, NOW, page, post


EMPTY = json.dumps({'version': signals.ARTICLE_VERSION, 'entries': []})


def original(number=0):
    return post(number, url=f'https://cohere.com/blog/owned-{number}')


class DurableFinanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-durable-finance-')
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'owned.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = dict(COHERE)

    def commit(self, rows, raw=EMPTY, *, prepared=True, connection=None):
        incoming = dashboard.prepare_cache_items(self.source['id'], rows) if prepared else rows
        update = dashboard.SourceRefresh(incoming, feed_digest='owned', finance_articles=raw)
        return dashboard.commit_source_refresh(connection or self.connection, self.source, update)

    def seed(self, count=1):
        rows = []
        raw = ''
        for number in range(count):
            item = original(number)
            raw = articles.enrich(self.source, [item], raw, fetch=lambda *_: ACQUISITION, now=NOW + number)
            rows.append(item)
        self.commit(rows, raw)
        return rows, raw

    def count(self, connection=None):
        connection = connection or self.connection
        with closing(BodyStore(connection)) as bodies, \
             closing(dashboard.make_queue_store(connection, [self.source], bodies)) as store:
            store.tick(NOW)
            count = store.counts()[1]['finance-updates'][0]
            self.assertEqual(count, len(store.rows(view='finance-updates')))
            self.assertEqual(store.counts(), store._count_values())
            self.assertEqual(bodies.cache_stats()['misses'], 0)
            return count

    def test_65_previously_observed_items_survive_64_entry_cache_eviction_and_failed_recheck(self):
        count = articles.MAX_CACHE_ENTRIES + 1
        rows, raw = self.seed(count)
        self.assertEqual(len(json.loads(raw)['entries']), 64)
        incoming = [original(number) for number in range(count)]
        fetch = mock.Mock(side_effect=TimeoutError('OWN_PRIVATE_ERROR'))
        raw = articles.enrich(self.source, incoming, raw, fetch=fetch, now=NOW + count)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(sum(bool(signals.article_match(row)) for row in incoming), 64)
        self.commit(incoming, raw)
        self.assertEqual(self.count(), 65, 'request-cache eviction removed a durable observation')
        with closing(dashboard.open_cache(self.path)) as restarted:
            self.assertEqual(self.count(restarted), 65)
            for item in dashboard.cached_items(restarted, self.source['id']):
                self.assertEqual(signals.article_match(item), 'acquisition')
        self.assertNotIn('OWN_PRIVATE_ERROR', raw)

    def test_empty_request_cache_retains_all_hints_with_bounded_indexed_incoming_probes(self):
        self.seed(65)
        queries = []
        self.connection.set_trace_callback(queries.append)
        try:
            self.commit([original(number) for number in range(65)])
        finally:
            self.connection.set_trace_callback(None)
        probes = [sql for sql in queries if sql.startswith('SELECT item_id,CASE WHEN json_valid(summary)')]
        self.assertEqual(len(probes), 3)
        self.assertTrue(all('source_id=' in sql and 'item_id IN (' in sql for sql in probes))
        plan = str(self.connection.execute('EXPLAIN QUERY PLAN ' + probes[0]).fetchall())
        self.assertIn('SEARCH items USING INDEX sqlite_autoindex_items', plan)
        self.assertEqual(self.count(), 65)

    def test_retention_never_decodes_original_bodies_and_preserves_flags_body_and_projection(self):
        rows, _ = self.seed()
        selected = dashboard.cached_items(self.connection, self.source['id'])[0]
        for flag in ('read', 'saved', 'hidden'):
            dashboard.set_item_flag(self.connection, self.source['id'], selected, flag, True)
        before = self.connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchall()
        item = original()
        item['body'] = 'OWN_LARGE_BODY_BEGIN' + 'complete ' * 200000 + 'OWN_LARGE_BODY_END'
        prepared = dashboard.prepare_cache_items(self.source['id'], [item])
        loads = json.loads
        def no_original(value, *args, **kwargs):
            if isinstance(value, str) and 'OWN_LARGE_BODY_BEGIN' in value:
                raise AssertionError('writer decoded original article JSON')
            return loads(value, *args, **kwargs)
        with mock.patch.object(json, 'loads', side_effect=no_original):
            self.commit(prepared, prepared=False)
        self.assertEqual(self.connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchall(), before)
        raw, summary, *projection = self.connection.execute('SELECT data,summary,' + ','.join(queue_store.PROJECTION_NAMES) + ' FROM items').fetchone()
        self.assertEqual(json.loads(raw)['body'], item['body'])
        self.assertEqual(signals.article_match(json.loads(raw)), 'acquisition')
        self.assertEqual(tuple(projection), queue_store.projection(summary, dashboard.timestamp_seconds))

    def test_successful_negative_clears_durable_hint_but_unknown_and_invalid_negative_do_not(self):
        self.seed()
        self.commit([original()])
        self.assertEqual(self.count(), 1)
        forged = original()
        forged['_finance_no_match'] = json.dumps({'version': signals.ARTICLE_VERSION, 'url': forged['url'],
                                                'title': '0' * 64, 'label': ''})
        self.commit([forged])
        self.assertEqual(self.count(), 1)
        checked = original()
        raw = articles.enrich(self.source, [checked], fetch=lambda *_: page('Only technical material.'), now=NOW)
        self.assertTrue(signals.article_no_match(checked))
        self.commit([checked], raw)
        self.assertEqual(self.count(), 0)
        self.commit([original()])
        self.assertEqual(self.count(), 0, 'an unknown check resurrected a cleared observation')

    def test_changed_title_or_url_same_cached_address_cannot_inherit_previous_hint(self):
        for field, value in (('title', 'Changed title'), ('url', 'https://cohere.com/blog/other')):
            with self.subTest(field=field):
                self.seed()
                selected = dashboard.cached_items(self.connection, self.source['id'])[0]
                changed = {**original(), field: value, '_item_id': selected['_item_id'], '_source_id': self.source['id']}
                self.commit([changed])
                self.assertEqual(self.count(), 0)

    def test_opt_out_does_not_retain_observation_and_source_ids_do_not_share_it(self):
        self.seed()
        self.source['id'] = 'another-owned-source'
        self.commit([original()])
        self.assertEqual(self.count(), 0)
        self.source = dict(COHERE)
        self.commit([original()], raw='')
        self.assertEqual(self.count(), 0)

    def test_invalidated_queue_projection_does_not_erase_a_bound_observation(self):
        self.seed()
        with self.connection:
            self.connection.execute("UPDATE items SET queue_version=0,queue_finance=''")
        self.commit([original()])
        self.assertEqual(self.count(), 1, 'derived queue invalidation erased an independent observation')

    def test_late_commit_error_rolls_back_retained_hint_body_flags_and_request_state_together(self):
        self.seed()
        before = self.connection.execute('SELECT * FROM items').fetchall()
        state = self.connection.execute('SELECT * FROM source_state').fetchall()
        with self.connection:
            self.connection.execute("CREATE TRIGGER owned_reject BEFORE UPDATE ON source_state "
                                    "BEGIN SELECT RAISE(ABORT,'owned reject'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.commit([{**original(), 'body': 'OWN_CHANGED_BODY'}])
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), state)

    def test_immutable_prepared_identity_rejects_mutable_or_unbound_addresses(self):
        prepared = dashboard.prepare_cache_items(self.source['id'], [original()])
        identity = prepared.rows[0].article
        self.assertTrue(observations.valid(identity))
        for bad in ({'url': identity.url}, ArticleIdentity('https://evil.invalid/page', identity.title_digest),
                    ArticleIdentity(identity.url, []), ArticleIdentity(identity.url, 'not a digest')):
            from dataclasses import replace
            with self.subTest(bad=type(bad).__name__), self.assertRaises(ValueError):
                cache_jobs.Refresh(self.source['id'], replace(prepared, rows=(prepared.rows[0]._replace(article=bad),)))

    def test_async_writer_handoff_counts_match_native_oracle_for_retained_and_cleared_hints(self):
        import test_cache_jobs as fixtures
        case = fixtures.CacheJobTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        item = original()
        articles.enrich(COHERE, [item], fetch=lambda *_: ACQUISITION, now=NOW)
        dashboard.cache_items(case.connection, 'b', [item], 30)
        writer = case.writer()
        case.run_job(writer, 'initial', None)
        for key, incoming, count in (('retain', original(), 1), ('clear', original(), 0)):
            if key == 'clear':
                articles.enrich(COHERE, [incoming], fetch=lambda *_: page('Technical material only.'), now=NOW)
            command = case.command('b', [incoming], finance_articles=EMPTY)
            result = case.run_job(writer, key, command)
            self.assertFalse(result.value.effect.error)
            packet = result.state.queue
            self.assertEqual(packet.count_values()[1]['finance-updates'], (count, count))
            self.assertEqual(packet.count_values(), queue_store.count_values(
                case.connection, packet.scope.settings, packet.scope.cutoff,
                include_filtered=packet.scope.include_filtered))


if __name__ == '__main__':
    unittest.main()
