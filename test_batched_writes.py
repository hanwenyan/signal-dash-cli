"""VALUES batches retain the original ordered, atomic upsert semantics."""
import contextlib
import hashlib
import sqlite3
import unittest
from unittest import mock

import item_cache
import dashboard
from benchmarks import refresh_contention


def post(number, body=None, *, note=''):
    result={'title':f'Post {number}', 'url':f'https://fixture.invalid/{number}',
            'body':body or f'OWN_{number}_α "quoted" \x00 COMPLETE_END'}
    if note:
        result.update(_kind='release-note',_note_digest=hashlib.sha256(note.encode()).hexdigest())
    return result


def snapshot(connection):
    return (connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),
            connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())


class BatchedWritesTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def exercise(self,connection,limit):
        with mock.patch.object(dashboard.time,'time',return_value=1000):
            dashboard.cache_items(connection,'feed',[post(i) for i in range(140)]+[post('note',note='first')],30)
            dashboard.cache_items(connection,'other',[post('other')],30)
        with connection:
            connection.execute('UPDATE items SET read=1,saved=(position%7=0),hidden=(position%11=0)')
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,limit)
        incoming=[post(i,f'NEW_OWN_{i}_COMPLETE_END') for i in range(138)]
        # The same identity crosses the 64-row boundary; last occurrence wins.
        incoming.insert(64,post(0,'LAST_DUPLICATE_COMPLETE_END'))
        # A note changed and then restored in one snapshot must remain unread.
        incoming.extend([post('note',note='second'),post('note',note='first'),
                         post('same-a',note='shared'),post('same-b',note='shared')])
        prepared=dashboard.prepare_cache_items('feed',incoming)
        with mock.patch.object(dashboard.time,'time',return_value=2000):
            dashboard.cache_items(connection,'feed',prepared,30,
                http_state=dashboard.SourceRefresh(prepared,request_key='key',etag='"tag"',feed_digest='complete'))
        self.assertEqual(connection.execute('SELECT read FROM items WHERE source_id=? AND item_id=?',
                         ('feed',dashboard.item_id('feed',post('note')))).fetchone()[0],0)
        return snapshot(connection)

    def test_complete_archive_and_http_state_match_original_writer_at_large_and_small_bind_limits(self):
        for limit in (250000,999,dashboard.ITEM_UPSERT_ROW.count('?')+3):
            with self.subTest(limit=limit),contextlib.closing(dashboard.open_cache(':memory:')) as current, \
                 contextlib.closing(dashboard.open_cache(':memory:')) as old:
                actual=self.exercise(current,limit)
                with mock.patch.object(item_cache,'upsert_prepared_items',refresh_contention.legacy_write):
                    expected=self.exercise(old,limit)
                self.assertEqual(actual,expected)

    def test_number_of_bound_rows_is_limited_even_when_sqlite_allows_more(self):
        with refresh_contention.measured_cache(':memory:') as connection:
            for limit,expected in ((250000,3),(999,5),(dashboard.ITEM_UPSERT_ROW.count('?')+3,130)):
                with self.subTest(limit=limit):
                    connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,limit)
                    prepared=dashboard.prepare_cache_items('feed',[post(i) for i in range(130)])
                    connection.probe_calls.clear()
                    connection.probe_active='write'
                    try:
                        with connection:
                            dashboard.upsert_prepared_items(connection,prepared,0,1000)
                    finally:
                        connection.probe_active=None
                    self.assertEqual(connection.probe_calls,{('write','execute'):expected})

    def test_varying_feed_sizes_use_only_seven_reusable_statement_binding_shapes(self):
        connection=mock.Mock()
        connection.getlimit.return_value=250000
        rows=[post(i) for i in range(64)]
        for size in range(1,65):
            dashboard.upsert_prepared_items(connection,dashboard.prepare_cache_items('feed',rows[:size]),0,1000)
        shapes={call.args[0].count(dashboard.ITEM_UPSERT_ROW) for call in connection.execute.call_args_list}
        self.assertEqual(shapes,{1,2,4,8,16,32,64})

    def test_failure_after_a_complete_batch_rolls_back_prior_batches_and_flags(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'feed',[post(0)],30)
            with connection:
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            before=snapshot(connection)
            prepared=dashboard.prepare_cache_items('feed',[post(i,'UPDATED') for i in range(140)])
            connection.execute("CREATE TRIGGER reject_later_batch BEFORE INSERT ON items "
                               "WHEN NEW.item_id='"+prepared.rows[100].identity+"' "
                               "BEGIN SELECT RAISE(ABORT,'controlled later batch failure'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError,'controlled later batch'):
                dashboard.cache_items(connection,'feed',prepared,30)
            self.assertEqual(snapshot(connection),before)

    def test_empty_prepared_snapshot_executes_no_insert(self):
        with refresh_contention.measured_cache(':memory:') as connection:
            connection.probe_active='write'
            dashboard.upsert_prepared_items(connection,dashboard.prepare_cache_items('feed',[]),0,1000)
            self.assertEqual(connection.probe_calls,{})

    def test_payload_budget_splits_large_rows_without_copying_or_truncating_originals(self):
        with refresh_contention.measured_cache(':memory:') as connection:
            rows=[post(i,'A'*300000+f'OWN_{i}_END') for i in range(3)]
            rows.append(post('oversized','B'*1048576+'OWN_OVERSIZED_END'))
            prepared=dashboard.prepare_cache_items('feed',rows)
            connection.probe_active='write'
            try:
                with connection:
                    dashboard.upsert_prepared_items(connection,prepared,0,1000)
            finally:
                connection.probe_active=None
            self.assertEqual(connection.probe_calls,{('write','execute'):4})
            self.assertEqual(connection.execute('SELECT data FROM items ORDER BY position').fetchall(),
                             [(row.data,) for row in prepared.rows])

    def test_restricted_bind_limit_fails_atomically_without_changing_original_content(self):
        # SQLite limits apply at compilation, not retroactively to cached
        # statements compiled by the seed. Exercise a fresh preparation.
        connect=sqlite3.connect
        def uncached(*args,**kwargs):
            return connect(*args,**kwargs,cached_statements=0)
        with mock.patch.object(dashboard.sqlite3,'connect',uncached):
            connection=dashboard.open_cache(':memory:')
        with contextlib.closing(connection):
            dashboard.cache_items(connection,'feed',[post(0)],30)
            before=snapshot(connection)
            connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,10)
            with self.assertRaisesRegex(sqlite3.OperationalError,'too many SQL variables'):
                dashboard.cache_items(connection,'feed',dashboard.prepare_cache_items('feed',[post(0,'NEW')]),30)
            self.assertEqual(snapshot(connection),before)


class RefreshContentionProbeTests(unittest.TestCase):
    def test_invalid_sizes_fail_before_creating_a_fixture(self):
        for options in ({'count':0},{'count':15001},{'source_count':2},{'source_count':41},
                        {'repetitions':0},{'repetitions':11},{'busy':2},{'switch_ms':0},
                        {'switch_ms':float('nan')},{'switch_ms':6},{'count':True},
                        {'repetitions':1.5},{'busy':True}):
            with self.subTest(options=options),mock.patch.object(refresh_contention.tempfile,'TemporaryDirectory',
                    side_effect=AssertionError('fixture created')),self.assertRaises(ValueError):
                refresh_contention.probe(**options)

    def test_real_cpu_pressure_keeps_frames_archive_badges_and_flags_identical(self):
        results=[refresh_contention.probe(24,3,1,busy) for busy in (0,1)]
        self.assertEqual(results[0]['frames'],results[1]['frames'])
        self.assertEqual(results[0]['archive_sha256'],results[1]['archive_sha256'])
        self.assertGreaterEqual(sum(results[1]['background_preparations']),1)
        for result in results:
            self.assertTrue(result['all_workers_closed'])
            self.assertTrue(result['full_count_parity'])
            self.assertTrue(result['flags_unchanged'])
            self.assertTrue(all(row[name]['thread_cpu_ms']>=0 for row in result['samples']
                                for name in ('before','commit','after','draw')))

    def test_original_writer_oracle_has_identical_content_and_uses_no_sql_trace_callback(self):
        with mock.patch.object(refresh_contention.MeasuredConnection,'set_trace_callback',
                               side_effect=AssertionError('trace would distort contention')):
            current=refresh_contention.probe(24,3,1)
            old=refresh_contention.probe(24,3,1,legacy=True)
        self.assertEqual(current['frames'],old['frames'])
        self.assertEqual(current['archive_sha256'],old['archive_sha256'])
        self.assertEqual((current['writer'],old['writer']),('values','row'))

    def test_optional_timeslice_experiment_restores_interpreter_after_seed_failure(self):
        original=refresh_contention.sys.getswitchinterval()
        with mock.patch.object(refresh_contention,'seed',side_effect=ValueError('controlled seed failure')):
            with self.assertRaisesRegex(ValueError,'controlled seed'):
                refresh_contention.probe(24,3,1,switch_ms=1)
        self.assertEqual(refresh_contention.sys.getswitchinterval(),original)


if __name__=='__main__':
    unittest.main()
