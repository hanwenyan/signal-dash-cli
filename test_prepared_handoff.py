"""Uncommitted metadata may reduce WAL handoff gaps, never confirm a write."""
from contextlib import closing
from dataclasses import replace
import gc
import sqlite3
import threading
import unittest
from unittest import mock
import weakref

import cache_backend
import dashboard
from cache_writer import _Transaction
from item_store import BodyStore
import queue_handoff
import queue_store
import test_cache_jobs as fixture


class PreparedHandoffTests(unittest.TestCase):
    setUp = fixture.CacheJobTests.setUp
    writer = fixture.CacheJobTests.writer
    results = fixture.CacheJobTests.results
    run_job = fixture.CacheJobTests.run_job
    freeze = fixture.CacheJobTests.freeze

    def parity(self, result, *, filtered=False):
        self.assertEqual(result.state.queue.count_values(), queue_store.count_values(
            self.connection, result.state.queue.scope.settings, self.view.cutoff, include_filtered=filtered))

    def test_wal_preview_keeps_old_epoch_readable_without_publishing_or_confirming(self):
        if not cache_backend.wal_reset_fixed():
            self.skipTest('runtime lacks the existing WAL safety gate')
        writer = self.writer()
        initial = self.run_job(writer, 'initial', None).state
        command = self.freeze('a', 'saved')
        reached, release = threading.Event(), threading.Event()
        observed = []
        original = self.owner.prepare
        def prepare(connection, receipt, view, **kwargs):
            value = original(connection, receipt, view, **kwargs)
            observed.append((connection.in_transaction, connection.execute('PRAGMA query_only').fetchone()[0],
                             value is not None))
            reached.set()
            if not release.wait(3):raise AssertionError('test did not release prepared state')
            return value
        try:
            with mock.patch.object(self.owner, 'prepare', prepare):
                self.assertTrue(self.owner.submit(writer, 'save', command, self.view))
                self.assertTrue(reached.wait(2))
                self.assertEqual(writer.poll(), [], 'uncommitted preview produced a receipt')
                self.assertIs(self.owner._collector._last, initial.queue)
                with closing(BodyStore(self.connection)) as bodies, \
                     closing(dashboard.make_queue_store(self.connection, self.sources, bodies)) as store:
                    store.cutoff = self.view.cutoff
                    self.connection.execute('PRAGMA query_only=ON').close()
                    frames = queue_handoff.ReaderFrames(store)
                    with frames.frame(initial.queue, queue_handoff.Scope.from_store(store)) as ready:
                        self.assertTrue(ready)
                        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (0,))
                release.set()
                result = self.results(writer)[0]
        finally:
            release.set()
        self.assertEqual(observed, [(True, 1, True)])
        self.assertEqual(result.outcome, 'committed')
        self.assertFalse(result.state_error)
        self.assertIs(self.owner._collector._last, result.state.queue)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (1,))
        self.parity(result)

    def test_optional_preview_failure_keeps_valid_write_and_uses_postcommit_collection(self):
        writer = self.writer()
        seen = []
        def fail(connection, *_args, **_kwargs):
            seen.append((connection.in_transaction, connection.execute('PRAGMA query_only').fetchone()[0]))
            raise ValueError('owned unavailable count hint')
        with mock.patch.object(self.owner, 'prepare', fail):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertEqual(seen, [(True, 1)])
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (1,))
        self.parity(result)

    def test_matched_prepared_counts_are_not_recomputed_after_commit(self):
        if not cache_backend.wal_reset_fixed():
            self.skipTest('runtime lacks the existing WAL safety gate')
        writer = self.writer()
        phase, calls = ['operation'], []
        prepare, collect, count = self.owner.prepare, self.owner.collect, queue_store.count_values
        def prepared(*args, **kwargs):
            phase[0] = 'prepare'
            return prepare(*args, **kwargs)
        def collected(*args, **kwargs):
            phase[0] = 'collect'
            return collect(*args, **kwargs)
        def counted(*args, **kwargs):
            calls.append(phase[0])
            return count(*args, **kwargs)
        with mock.patch.object(self.owner, 'prepare', prepared), \
             mock.patch.object(self.owner, 'collect', collected), \
             mock.patch.object(queue_store, 'count_values', counted):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertIn('prepare', calls)
        self.assertNotIn('collect', calls)
        self.parity(result)

    def test_late_preparation_failure_discards_candidate_before_postcommit_fallback(self):
        writer = self.writer()
        original, collect = self.owner.prepare, self.owner.collect
        references, candidates = [], []
        def late_failure(*args, **kwargs):
            value = original(*args, **kwargs)
            if value is not None:references.append(weakref.ref(value))
            raise ValueError('owned error after counts were prepared')
        def observed_collect(*args, **kwargs):
            candidates.append(kwargs.get('_prepared'))
            return collect(*args, **kwargs)
        with mock.patch.object(self.owner, 'prepare', late_failure), \
             mock.patch.object(self.owner, 'collect', observed_collect):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertEqual(candidates, [None])
        gc.collect()
        self.assertTrue(all(reference() is None for reference in references))
        self.parity(result)

    def test_metadata_dml_is_rejected_without_rolling_back_the_valid_mutation(self):
        writer = self.writer()
        errors = []
        def bad_prepare(connection, *_args, **_kwargs):
            try:connection.execute("UPDATE items SET hidden=1 WHERE source_id='b'").close()
            except sqlite3.OperationalError as error:
                errors.append(getattr(error, 'sqlite_errorcode', 0) & 255)
                raise
        with mock.patch.object(self.owner, 'prepare', bad_prepare):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertEqual(errors, [sqlite3.SQLITE_READONLY])
        self.assertEqual(self.connection.execute('SELECT SUM(saved),SUM(hidden) FROM items').fetchone(), (1, 0))
        self.parity(result)

    def test_failed_commit_does_not_publish_or_retain_the_prepared_snapshot(self):
        class Rejected(sqlite3.Connection):
            def commit(inner):raise sqlite3.OperationalError('owned commit rejected')
        writer = self.writer(Rejected)
        candidates = []
        original = self.owner.prepare
        def observe(*args, **kwargs):
            value = original(*args, **kwargs)
            if value is not None:candidates.append(weakref.ref(value))
            return value
        with mock.patch.object(self.owner, 'prepare', observe):
            self.assertTrue(self.owner.submit(writer, 'save', self.freeze('a', 'saved'), self.view))
            result = self.results(writer)[0]
        self.assertEqual(result.outcome, 'failed')
        self.assertIsNone(result.state)
        self.assertIsNone(self.owner._collector._last)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (0,))
        gc.collect()
        self.assertTrue(all(reference() is None for reference in candidates))
        if cache_backend.wal_reset_fixed():self.assertEqual(len(candidates), 1)

    def test_ambiguous_commit_cannot_publish_a_preview_or_claim_rollback(self):
        class Ambiguous(sqlite3.Connection):
            def commit(inner):
                super().commit()
                raise sqlite3.OperationalError('owned ambiguous commit')
        writer = self.writer(Ambiguous)
        self.assertTrue(self.owner.submit(writer, 'save', self.freeze('a', 'saved'), self.view))
        result = self.results(writer)[0]
        self.assertEqual(result.outcome, 'unknown')
        self.assertIsNone(result.state)
        self.assertIsNone(self.owner._collector._last)
        self.assertTrue(writer.closed)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (1,))

    def test_preparer_that_ends_the_transaction_stops_admission_as_unknown(self):
        writer = self.writer()
        def bad_prepare(connection, *_args, **_kwargs):connection.commit()
        with mock.patch.object(self.owner, 'prepare', bad_prepare):
            self.assertTrue(self.owner.submit(writer, 'save', self.freeze('a', 'saved'), self.view))
            result = self.results(writer)[0]
        self.assertEqual(result.outcome, 'unknown')
        self.assertIsNone(result.state)
        self.assertTrue(writer.closed)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (1,))

    def test_failed_preparation_mode_restore_stops_writer_without_confirming_save(self):
        class BadRestore(sqlite3.Connection):
            def execute(inner, sql, *args, **kwargs):
                if sql == 'PRAGMA query_only=OFF' and inner.in_transaction:
                    raise sqlite3.OperationalError('owned preparation mode restore failure')
                return super().execute(sql, *args, **kwargs)
        writer = self.writer(BadRestore)
        self.assertTrue(self.owner.submit(writer, 'save', self.freeze('a', 'saved'), self.view))
        result = self.results(writer)[0]
        self.assertEqual(result.outcome, 'failed')
        self.assertIsNone(result.state)
        self.assertTrue(writer.closed)
        self.assertTrue(writer.error)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (0,))

    def test_rollback_journal_skips_precommit_collection(self):
        self.connection.execute('PRAGMA journal_mode=DELETE').close()
        writer = self.writer()
        calls = []
        def forbidden(*_args, **_kwargs):
            calls.append(True)
            raise AssertionError('rollback journal preview')
        with mock.patch.object(self.owner._collector, 'capture', forbidden):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertEqual(calls, [])
        self.parity(result)

    def test_runtime_without_wal_fix_skips_precommit_collection(self):
        writer = self.writer()
        calls = []
        def forbidden(*_args, **_kwargs):
            calls.append(True)
            raise AssertionError('unsafe runtime preview')
        with mock.patch.object(cache_backend, 'wal_reset_fixed', lambda:False), \
             mock.patch.object(self.owner._collector, 'capture', forbidden):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertEqual(calls, [])
        self.parity(result)

    def test_newer_committed_epoch_rejects_the_old_preview(self):
        writer = self.writer()
        original = self.owner.collect
        def changed(connection, receipt, view, **kwargs):
            connection.execute('PRAGMA query_only=OFF').close()
            connection.execute('BEGIN IMMEDIATE').close()
            def other(transaction):
                transaction.execute("UPDATE items SET saved=1 WHERE source_id='a' AND position=1").close()
                return True
            self.owner._session.operation(other)(_Transaction(connection))
            connection.commit()
            connection.execute('PRAGMA query_only=ON').close()
            return original(connection, receipt, view, **kwargs)
        with mock.patch.object(self.owner, 'collect', changed):
            self.assertTrue(self.owner.submit(writer, 'save', self.freeze('a', 'saved'), self.view))
            result = self.results(writer)[0]
        self.assertEqual(result.outcome, 'committed')
        self.assertIsNone(result.state)
        self.assertTrue(result.state_error)
        self.assertIsNone(self.owner._collector._last)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(), (2,))

    def test_changed_filter_scope_recounts_instead_of_reusing_a_preview(self):
        dashboard.cache_items(self.connection, 'a', [fixture.post('First', author='configured'),
                                                   fixture.post('Second', author='other')], 30)
        writer = self.writer()
        original = self.owner.collect
        def changed(connection, receipt, view, **kwargs):
            return original(connection, receipt, replace(view, include_filtered=True), **kwargs)
        with mock.patch.object(self.owner, 'collect', changed):
            result = self.run_job(writer, 'save', self.freeze('a', 'saved'))
        self.assertTrue(result.state.queue.scope.include_filtered)
        self.parity(result, filtered=True)


class CollectorPreviewTests(unittest.TestCase):
    def test_preview_requires_active_read_only_transaction_and_never_adopts_or_closes_it(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            session = queue_handoff.Session.start(connection)
            applied = session.observe(connection)
            scope = queue_handoff.Scope((), False, 0)
            collector = queue_handoff.Collector()
            connection.execute('PRAGMA query_only=ON').close()
            with self.assertRaisesRegex(ValueError, 'active transaction'):
                collector.capture(connection, applied, scope, preview=True)
            connection.execute('PRAGMA query_only=OFF').close()
            connection.execute('BEGIN IMMEDIATE').close()
            with self.assertRaisesRegex(ValueError, 'read-only mode'):
                collector.capture(connection, applied, scope, preview=True)
            connection.execute('PRAGMA query_only=ON').close()
            value = collector.capture(connection, applied, scope, preview=True)
            self.assertEqual(value.mark, applied.mark)
            self.assertTrue(connection.in_transaction)
            self.assertIsNone(collector._last)
            connection.rollback()

    def test_preview_failure_leaves_outer_transaction_owned_by_writer(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            session = queue_handoff.Session.start(connection)
            applied = session.observe(connection)
            collector = queue_handoff.Collector()
            connection.execute('BEGIN IMMEDIATE').close()
            connection.execute('PRAGMA query_only=ON').close()
            with mock.patch.object(queue_store, 'count_values', side_effect=ValueError('owned count failure')):
                with self.assertRaisesRegex(ValueError, 'owned count failure'):
                    collector.capture(connection, applied, queue_handoff.Scope((), False, 0), preview=True)
            self.assertTrue(connection.in_transaction)
            self.assertIsNone(collector._last)
            connection.rollback()


if __name__ == '__main__':
    unittest.main()
