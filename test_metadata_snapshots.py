"""Unchanged model/filing metadata must not reimport complete cached rows."""
from contextlib import closing, contextmanager
import json
import sqlite3
import unittest
from unittest import mock

import item_cache
import dashboard
import finance_sources
from item_store import BodyStore
from test_finance_sources import payload, record, source


NOW = 1792108800


def scenarios():
    models = [{'id': f'OwnedLab/Model-{i}', 'createdAt': '2026-10-15T12:00:00Z',
               'private': False, 'pipeline_tag': 'text-generation', 'tags': ['license:apache-2.0']}
              for i in range(3)]
    filings = [record(number=i + 1) for i in range(3)]
    return (
        ({'id': 'models', 'title': 'Owned models', 'type': 'huggingface', 'author': 'OwnedLab',
          'limit': '20', 'url': dashboard.feed_sources.hub_url('OwnedLab', '20')},
         json.dumps(models).encode(), json.dumps([{**row, 'tags': ['license:mit']} if i == 2 else row
                                                 for i, row in enumerate(models)]).encode(), b'[]'),
        ({**source(), 'id': 'filings', '_sec_contact': 'reader@example.com'},
         payload(*filings), payload(*filings[:2], {**filings[2], 'primaryDocDescription': 'OWN_CHANGED_END'}),
         payload(record('4'))),
    )


class MetadataSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(dashboard.clear_content_caches)
        self.clock = mock.patch.object(dashboard.time, 'time', return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.gate = mock.patch.object(finance_sources.REQUEST_GATE, 'wait')
        self.gate.start()
        self.addCleanup(self.gate.stop)

    @contextmanager
    def fetched(self, data, tag='"owned"'):
        def fetch(url, *, response_metadata=None, **options):
            if response_metadata is not None:
                response_metadata.update(reusable='1', etag=tag, last_modified='')
            return data
        with mock.patch.object(dashboard, 'fetch_url', side_effect=fetch) as calls:
            yield calls

    def seed(self, connection, config, data):
        with self.fetched(data):
            initial = dashboard.refresh_source(config)
        dashboard.commit_source_refresh(connection, config, initial)
        return initial

    def state(self, connection, config):
        dashboard.load_source_state(connection, config)
        return {field: config.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}

    def originals(self, connection):
        return connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()

    def test_identical_complete_responses_skip_preparation_and_item_writes_preserving_flags(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, data)
                self.assertTrue(initial.feed_digest)
                selected = dashboard.cached_items(connection, config['id'])[0]
                for flag in ('read', 'saved', 'hidden'):
                    dashboard.set_item_flag(connection, config['id'], selected, flag, True)
                before = self.originals(connection)
                state = self.state(connection, config)
                with self.fetched(data, '"fresh"') as calls, \
                     mock.patch.object(item_cache, 'prepare_cache_items', side_effect=AssertionError('unchanged preparation')):
                    update = dashboard.refresh_prepared_source(config, state)
                self.assertEqual(calls.call_count, 1)
                self.assertIsNone(update.items)
                self.assertEqual(update.feed_digest, initial.feed_digest)
                changes = connection.total_changes
                with mock.patch.object(dashboard.time, 'time', return_value=NOW + 300), \
                     mock.patch.object(item_cache, 'cache_items', side_effect=AssertionError('unchanged import')):
                    self.assertFalse(dashboard.commit_source_refresh(connection, config, update))
                self.assertEqual(connection.total_changes - changes, 1)
                self.assertEqual(self.originals(connection), before)
                self.assertEqual(connection.execute('SELECT refreshed_at,checked_at,content_at,etag,feed_digest FROM source_state').fetchone(),
                                 (NOW + 300, NOW + 300, NOW + 300, '"fresh"', initial.feed_digest))

    def test_changed_later_record_is_committed_completely_without_losing_flags(self):
        for config, data, changed, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, data)
                selected = dashboard.cached_items(connection, config['id'])[-1]
                for flag in ('read', 'saved', 'hidden'):
                    dashboard.set_item_flag(connection, config['id'], selected, flag, True)
                with self.fetched(changed):
                    update = dashboard.refresh_prepared_source(config, self.state(connection, config))
                self.assertIsInstance(update.items, dashboard.PreparedItems)
                self.assertNotEqual(update.feed_digest, initial.feed_digest)
                self.assertTrue(dashboard.commit_source_refresh(connection, config, update))
                stored = connection.execute('SELECT data,read,saved,hidden FROM items WHERE source_id=? AND item_id=?',
                                            (config['id'], selected['_item_id'])).fetchone()
                self.assertEqual(stored[1:], (1, 1, 1))
                self.assertIn('mit' if config['type'] == 'huggingface' else 'OWN_CHANGED_END', json.loads(stored[0])['body'])

    def test_request_retention_and_cache_validity_changes_cannot_reuse_an_old_snapshot(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                self.seed(connection, config, data)
                state = self.state(connection, config)
                cases = (({**config, 'title': 'Renamed'}, state, False),
                         ({**config, 'limit': '2'}, state, False),
                         ({**config, 'retain_unread': 'False'}, state, False),
                         (config, {**state, 'cache_available': ''}, False),
                         (config, {**state, 'date_available': ''}, False),
                         (config, {**state, 'feed_digest': ''}, False),
                         (config, state, True))
                for candidate, receipt, force in cases:
                    with self.subTest(candidate=candidate, force=force), self.fetched(data):
                        self.assertIsNotNone(dashboard.refresh_source(candidate, receipt, force).items)

    def test_raw_content_mutation_rejects_an_inflight_unchanged_receipt_then_recovers(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                self.seed(connection, config, data)
                with self.fetched(data):
                    unchanged = dashboard.refresh_source(config, self.state(connection, config))
                self.assertIsNone(unchanged.items)
                with connection:
                    connection.execute("UPDATE items SET data=json_set(data,'$.body','OWN_RAW_EDIT_END')")
                before = self.originals(connection), connection.execute('SELECT * FROM source_state').fetchall()
                with self.assertRaisesRegex(ValueError, 'no matching committed snapshot'):
                    dashboard.commit_source_refresh(connection, config, unchanged)
                self.assertEqual((self.originals(connection), connection.execute('SELECT * FROM source_state').fetchall()), before)
                with self.fetched(data):
                    recovered = dashboard.refresh_source(config, self.state(connection, config))
                self.assertIsNotNone(recovered.items)
                dashboard.commit_source_refresh(connection, config, recovered)
                self.assertFalse(any('OWN_RAW_EDIT_END' in row[0] for row in connection.execute('SELECT data FROM items')))

    def test_empty_snapshot_can_skip_identical_content_but_not_a_new_model_or_filing(self):
        for config, data, _, empty in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, empty)
                self.assertEqual(initial.items, [])
                self.assertTrue(initial.feed_digest)
                with self.fetched(empty):
                    unchanged = dashboard.refresh_source(config, self.state(connection, config))
                self.assertIsNone(unchanged.items)
                self.assertFalse(dashboard.commit_source_refresh(connection, config, unchanged))
                with self.fetched(data):
                    arrived = dashboard.refresh_source(config, self.state(connection, config))
                self.assertEqual(len(arrived.items), 3)
                self.assertNotEqual(arrived.feed_digest, initial.feed_digest)

    def test_irrelevant_transport_metadata_and_json_formatting_do_not_rewrite_reader_content(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                self.seed(connection, config, data)
                raw = json.loads(data)
                if isinstance(raw, list):
                    for row in raw:
                        row['downloads'] = 123456
                else:
                    raw['unconsumedFutureField'] = 'noise'
                different_bytes = json.dumps(raw, indent=2, sort_keys=True).encode()
                with self.fetched(different_bytes):
                    self.assertIsNone(dashboard.refresh_source(config, self.state(connection, config)).items)

    def test_reordering_equal_date_records_changes_the_complete_selection_fingerprint(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, data)
                raw = json.loads(data)
                if isinstance(raw, list):
                    raw.reverse()
                else:
                    for values in raw['filings']['recent'].values():
                        values.reverse()
                with self.fetched(json.dumps(raw).encode()):
                    update = dashboard.refresh_source(config, self.state(connection, config))
                self.assertIsNotNone(update.items)
                self.assertNotEqual(update.feed_digest, initial.feed_digest)
                self.assertEqual([row['id'] for row in update.items], [row['id'] for row in reversed(initial.items)])

    def test_http_304_still_preserves_the_complete_content_time_and_fingerprint(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, data)
                before = self.originals(connection)
                def unchanged(url, *, headers=None, response_metadata=None, **options):
                    self.assertEqual(headers['If-None-Match'], '"owned"')
                    response_metadata.update(reusable='1', etag='"owned"', last_modified='')
                    raise dashboard.SourceNotModified
                with mock.patch.object(dashboard, 'fetch_url', side_effect=unchanged), \
                     mock.patch.object(dashboard.time, 'time', return_value=NOW + 300):
                    update = dashboard.refresh_source(config, self.state(connection, config))
                    self.assertEqual(update.feed_digest, '')
                    self.assertFalse(dashboard.commit_source_refresh(connection, config, update))
                self.assertEqual(self.originals(connection), before)
                self.assertEqual(connection.execute('SELECT content_at,checked_at,feed_digest FROM source_state').fetchone(),
                                 (NOW, NOW + 300, initial.feed_digest))

    def test_identical_full_refresh_clears_a_previous_error_without_rewriting_items(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                initial = self.seed(connection, config, data)
                dashboard.record_source_error(connection, config['id'], 'owned failure', initial.attempt_key)
                before = self.originals(connection)
                with self.fetched(data):
                    update = dashboard.refresh_source(config, self.state(connection, config))
                self.assertIsNone(update.items)
                dashboard.commit_source_refresh(connection, config, update)
                self.assertEqual(connection.execute('SELECT error,failures FROM source_state').fetchone(), ('', 0))
                self.assertEqual(self.originals(connection), before)

    def test_health_only_commit_keeps_warmed_metadata_pages_and_counts_without_item_reads(self):
        for config, data, _, _ in scenarios():
            with self.subTest(kind=config['type']), closing(dashboard.open_cache(':memory:')) as connection:
                self.seed(connection, config, data)
                with closing(BodyStore(connection)) as bodies, \
                     closing(dashboard.make_queue_store(connection, [config], bodies)) as queues:
                    counts = queues.counts()
                    page = [(row['_item_id'], row['title']) for row in queues.rows(source_id=config['id'])]
                    generation = queues.generation
                    with self.fetched(data):
                        unchanged = dashboard.refresh_source(config, self.state(connection, config))
                    self.assertFalse(dashboard.commit_source_refresh(connection, config, unchanged))
                    dashboard.load_source_state(connection, config)
                    queues.acknowledge_health()
                    def authorize(action, table, column, *_):
                        return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' else sqlite3.SQLITE_OK
                    connection.set_authorizer(authorize)
                    try:
                        self.assertEqual(queues.counts(), counts)
                        self.assertEqual([(row['_item_id'], row['title']) for row in queues.rows(source_id=config['id'])], page)
                    finally:
                        connection.set_authorizer(None)
                    self.assertEqual(queues.generation, generation)
                    self.assertEqual(bodies.cache_stats()['misses'], 0)

    def test_headless_workers_report_both_sources_unchanged_with_no_cache_preparation(self):
        configs = []
        responses = {}
        with closing(dashboard.open_cache(':memory:')) as connection:
            for config, data, _, _ in scenarios():
                self.seed(connection, config, data)
                configs.append(config)
                responses[config['type']] = data
            before = self.originals(connection)
            def fetch(url, *, response_metadata=None, **options):
                if response_metadata is not None:
                    response_metadata.update(reusable='1', etag='"new"', last_modified='')
                return responses['huggingface' if 'huggingface.co' in url else 'sec']
            with mock.patch.object(dashboard, 'fetch_url', side_effect=fetch) as calls, \
                 mock.patch.object(dashboard, 'collection_due', return_value=True), \
                 mock.patch.object(item_cache, 'prepare_cache_items', side_effect=AssertionError('unchanged rows prepared')):
                result = dashboard.refresh_once(connection, configs, timeout_seconds=3)
            self.assertEqual((result['unchanged'], result['updated'], result['failed']), (2, 0, 0))
            self.assertEqual(calls.call_count, 2)
            self.assertEqual(self.originals(connection), before)


if __name__ == '__main__':
    unittest.main()
