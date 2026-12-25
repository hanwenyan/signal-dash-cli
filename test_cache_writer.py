"""Owned write-queue contracts; this is not live dashboard integration proof."""
import copy
import gc
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import weakref

import cache_backend
from cache_writer import SerialWrites
import dashboard


def note(body):
    return {'id':'owned:note','_kind':'release-note','title':'Owned note',
            'url':'https://fixture.invalid/notes#owned','body':body,
            '_note_digest':hashlib.sha256(body.encode()).hexdigest()}


class CacheWriterTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-serial-write-')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'owned.sqlite3'
        self.connection=dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.original={'title':'Alpha','url':'https://fixture.invalid/a','body':'OWN_OLD_COMPLETE'}
        dashboard.cache_items(self.connection,'a',[self.original,note('OWN_OLD_NOTE')],30)
        self.items=dashboard.cached_items(self.connection,'a')

    def connect(self, kind=sqlite3.Connection):
        connection=sqlite3.connect(self.path,timeout=.02,factory=kind)
        connection.execute('PRAGMA synchronous=FULL').close()
        connection.execute('PRAGMA wal_autocheckpoint=1000').close()
        return connection

    def worker(self, factory=None, maximum=8, ready=True):
        writer=SerialWrites(factory or self.connect,max_pending=maximum)
        self.addCleanup(lambda:self.assertTrue(writer.close(2),'owned writer did not stop'))
        if ready:
            self.assertTrue(writer.ready.wait(2))
            self.assertFalse(writer.error)
        return writer

    def results(self, writer, count=1):
        result=[]
        deadline=time.monotonic()+3
        while len(result)<count and time.monotonic()<deadline:
            result.extend(writer.poll(64))
            if len(result)<count:
                threading.Event().wait(.001)
        self.assertEqual(len(result),count)
        return result

    def snapshot(self):
        return (self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),
                self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())

    def flag(self, connection, flag, value=True):
        owned=copy.deepcopy(self.items[0])
        return dashboard.set_item_flag(connection,'a',owned,flag,value)

    def test_factory_operation_and_close_stay_on_one_non_ui_thread_with_full_durability(self):
        owners=[]
        class Connection(sqlite3.Connection):
            def close(inner):
                owners.append(('close',threading.get_ident()))
                super().close()
        def factory():
            owners.append(('open',threading.get_ident()))
            return self.connect(Connection)
        writer=self.worker(factory)
        def operation(connection):
            owners.append(('write',threading.get_ident()))
            self.flag(connection,'saved')
            return True
        writer.submit('save',operation,collect=lambda connection,_:cache_backend.describe(connection))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertTrue(result.value)
        self.assertEqual(result.state['synchronous'],2)
        self.assertEqual(result.state['automatic_checkpoint_pages'],1000)
        self.assertEqual(result.state['journal'],self.connection.execute('PRAGMA journal_mode').fetchone()[0])
        self.assertTrue(writer.close(1))
        self.assertEqual([kind for kind,_ in owners],['open','write','close'])
        self.assertEqual(len({owner for _,owner in owners}),1)
        self.assertNotEqual(owners[0][1],threading.get_ident())

    def test_late_failure_rolls_back_several_successful_existing_helper_scopes(self):
        before=self.snapshot()
        prepared=dashboard.prepare_cache_items('a',[{**self.original,'body':'OWN_UNCOMMITTED_END'}])
        writer=self.worker()
        def operation(connection):
            dashboard.cache_items(connection,'a',prepared,30)
            self.flag(connection,'saved')
            raise ValueError('owned late failure')
        writer.submit('failed',operation)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('owned late failure',result.error)
        self.assertEqual(self.snapshot(),before)
        writer.submit('next',lambda connection:self.flag(connection,'saved'))
        self.assertEqual(self.results(writer)[0].outcome,'committed')

    def test_caught_sqlite_rollback_cannot_restart_the_lost_outer_transaction(self):
        self.connection.execute('CREATE TABLE owned_unique(value INTEGER UNIQUE)').close()
        with self.connection:self.connection.execute('INSERT INTO owned_unique VALUES(1)').close()
        for scope in (False,True):
            with self.subTest(helper_scope=scope):
                with self.connection:self.connection.execute('UPDATE items SET read=0,saved=0').close()
                writer=self.worker()
                def operation(connection):
                    connection.execute('UPDATE items SET read=1').close()
                    try:connection.execute('INSERT OR ROLLBACK INTO owned_unique VALUES(1)').close()
                    except sqlite3.IntegrityError:pass
                    if scope:
                        with connection:connection.execute('UPDATE items SET saved=1').close()
                    else:connection.execute('UPDATE items SET saved=1').close()
                    return True
                writer.submit('lost-outer',operation)
                result=self.results(writer)[0]
                self.assertEqual(result.outcome,'unknown')
                self.assertEqual(self.connection.execute('SELECT read,saved FROM items').fetchall(),[(0,0),(0,0)])
                self.assertFalse(writer.submit('unsafe-retry',lambda _:True))
                self.assertTrue(writer.close(1))

    def test_refresh_and_flag_operations_are_fifo_and_old_note_receipts_stay_rejected(self):
        old_note=copy.deepcopy(self.items[1])
        latest=dashboard.prepare_cache_items('a',[self.original,note('OWN_NEW_NOTE')])
        writer=self.worker()
        writer.submit('refresh',lambda connection:dashboard.cache_items(connection,'a',latest,30))
        writer.submit('stale-read',lambda connection:dashboard.set_item_flag(connection,'a',old_note,'read',True))
        writer.submit('save',lambda connection:self.flag(connection,'saved'))
        writer.submit('hide',lambda connection:self.flag(connection,'hidden'))
        results=self.results(writer,4)
        self.assertEqual([result.key for result in results],['refresh','stale-read','save','hide'])
        self.assertTrue(all(result.outcome=='committed' for result in results))
        self.assertFalse(results[1].value)
        stored=self.connection.execute('SELECT json_extract(data,\'$.body\'),read,saved,hidden FROM items ORDER BY position').fetchall()
        self.assertEqual(stored,[('OWN_OLD_COMPLETE',0,1,1),('OWN_NEW_NOTE',0,0,0)])
        self.assertEqual(self.items[0]['_saved'],'0')  # Worker only received an owned copy.

    def test_caught_stale_group_rolls_back_prior_members_without_aborting_outer_job(self):
        stale=copy.deepcopy(self.items[1])
        dashboard.cache_items(self.connection,'a',[self.original,note('OWN_NEW_NOTE')],30)
        grouped={'_group_items':[copy.deepcopy(self.items[0]),stale]}
        before=self.snapshot()
        writer=self.worker()
        writer.submit('group',lambda connection:dashboard.set_item_flag(connection,'virtual',grouped,'read',True))
        result=self.results(writer)[0]
        self.assertEqual((result.outcome,result.value),('committed',False))
        self.assertEqual(self.snapshot(),before)

    def test_precommit_failure_rolls_back_and_never_acknowledges_saved(self):
        class Connection(sqlite3.Connection):
            def commit(inner):
                raise sqlite3.OperationalError('owned commit rejected')
        writer=self.worker(lambda:self.connect(Connection))
        before=self.snapshot()
        writer.submit('save',lambda connection:self.flag(connection,'saved'))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('commit rejected',result.error)
        self.assertEqual(self.snapshot(),before)

    def test_error_after_commit_is_unknown_stops_admission_and_does_not_claim_rollback(self):
        started,release=threading.Event(),threading.Event()
        class Connection(sqlite3.Connection):
            def commit(inner):
                super().commit()
                raise sqlite3.OperationalError('owned error after commit')
        writer=self.worker(lambda:self.connect(Connection))
        self.addCleanup(release.set)
        def first(connection):
            self.flag(connection,'saved')
            started.set()
            self.assertTrue(release.wait(2))
        writer.submit('uncertain',first)
        self.assertTrue(started.wait(2))
        writer.submit('must-not-run',lambda connection:self.flag(connection,'hidden'))
        release.set()
        results={result.key:result for result in self.results(writer,2)}
        self.assertEqual(results['uncertain'].outcome,'unknown')
        self.assertEqual(results['must-not-run'].outcome,'cancelled')
        self.assertTrue(writer.stopped.wait(2))
        self.assertIn('unknown',writer.error)
        self.assertFalse(writer.submit('retry',lambda connection:None))
        self.assertEqual(self.connection.execute('SELECT saved,hidden FROM items ORDER BY position LIMIT 1').fetchone(),(1,0))

    def test_post_commit_collection_failure_cannot_turn_success_into_failed_write(self):
        writer=self.worker()
        def collect(connection,value):
            connection.execute('UPDATE items SET hidden=1')  # Must be read-only.
        writer.submit('save',lambda connection:self.flag(connection,'saved'),collect=collect)
        result=self.results(writer)[0]
        self.assertEqual((result.outcome,result.value),('committed',True))
        self.assertIn('readonly',result.state_error)
        self.assertIsNone(result.state)
        self.assertEqual(self.connection.execute('SELECT saved,hidden FROM items ORDER BY position LIMIT 1').fetchone(),(1,0))
        writer.submit('hide',lambda connection:self.flag(connection,'hidden'))
        self.assertEqual(self.results(writer)[0].outcome,'committed')

    def test_close_cancels_queued_work_but_preserves_a_racing_committed_receipt(self):
        started,release=threading.Event(),threading.Event()
        writer=self.worker()
        self.addCleanup(release.set)
        def operation(connection):
            self.flag(connection,'saved')
            started.set()
            self.assertTrue(release.wait(2))
            return 'OWN_COMMITTED'
        writer.submit('running',operation)
        self.assertTrue(started.wait(2))
        writer.submit('queued',lambda connection:self.flag(connection,'hidden'))
        self.assertFalse(writer.close(0))
        self.assertFalse(writer.stopped.is_set())
        release.set()
        self.assertTrue(writer.stopped.wait(2))
        results={result.key:result for result in self.results(writer,2)}
        self.assertEqual((results['running'].outcome,results['running'].value),('committed','OWN_COMMITTED'))
        self.assertEqual(results['queued'].outcome,'cancelled')
        self.assertEqual(self.connection.execute('SELECT saved,hidden FROM items ORDER BY position LIMIT 1').fetchone(),(1,0))

    def test_long_sql_interrupt_rolls_back_the_entire_operation_and_stops_its_owner(self):
        started=threading.Event()
        def factory():
            connection=self.connect()
            connection.set_progress_handler(lambda:started.set() or 0,1000)
            return connection
        writer=self.worker(factory)
        before=self.snapshot()
        def operation(connection):
            self.flag(connection,'saved')
            connection.execute('WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<100000000) SELECT sum(x) FROM n').fetchone()
        writer.submit('long',operation)
        self.assertTrue(started.wait(2))
        self.assertTrue(writer.close(2))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('interrupted',result.error)
        self.assertEqual(self.snapshot(),before)

    def test_pending_limit_includes_completed_unconsumed_results_and_duplicate_keys(self):
        collected=threading.Event()
        writer=self.worker(maximum=2)
        self.assertTrue(writer.submit('one',lambda connection:1))
        self.assertTrue(writer.submit('two',lambda connection:2,collect=lambda connection,value:collected.set()))
        self.assertTrue(collected.wait(2))
        self.assertEqual(writer.pending,('one','two'))
        self.assertFalse(writer.submit('one',lambda connection:3))
        self.assertFalse(writer.submit('three',lambda connection:3))
        self.assertEqual(writer.poll()[0].key,'one')
        self.assertTrue(writer.submit('three',lambda connection:3))
        self.assertEqual([result.key for result in self.results(writer,2)],['two','three'])

    def test_idle_worker_does_not_retain_consumed_job_payload_or_callable(self):
        class Payload:
            pass
        payload=Payload()
        reference=weakref.ref(payload)
        operation=lambda connection,owned=payload:bool(owned)
        writer=self.worker()
        writer.submit('payload',operation)
        del operation,payload
        self.assertEqual(self.results(writer)[0].outcome,'committed')
        deadline=time.monotonic()+2
        while reference() is not None and time.monotonic()<deadline:
            gc.collect()
            threading.Event().wait(.001)
        self.assertIsNone(reference())
        self.assertFalse(writer.pending)
        self.assertFalse(writer.stopped.is_set())

    def test_interrupted_preparation_releases_payload_without_waiting_for_cyclic_gc(self):
        class Payload:
            def __init__(self):self.data='owned ' * (512 * 1024)
        class Interrupted(sqlite3.OperationalError):
            sqlite_errorcode=sqlite3.SQLITE_INTERRUPT
        writer=self.worker()
        enabled=gc.isenabled()
        gc.disable()
        try:
            payload=Payload()
            reference=weakref.ref(payload)
            def operation(connection,owned=payload):
                connection.execute('UPDATE items SET saved=1 WHERE position=0').close()
                return bool(owned)
            def prepare(connection,value):
                connection.rollback()
                raise Interrupted('owned preparation interrupted with outer rollback')
            self.assertTrue(writer.submit('payload',operation,prepare=prepare))
            del operation,payload
            # The barrier begins only after the first request has been removed
            # from the worker's locals; no race with publication/cleanup.
            self.assertTrue(writer.submit('barrier',lambda connection:True))
            results=self.results(writer,2)
            self.assertEqual([result.outcome for result in results],['failed','committed'])
            self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone(),(0,))
            self.assertIsNone(reference(),'failed preparation retained its request through an exception traceback')
        finally:
            if enabled:gc.enable()
            gc.collect()

    def test_close_before_factory_finishes_cancels_and_releases_queued_payloads(self):
        started,release=threading.Event(),threading.Event()
        class Payload:
            pass
        payload=Payload()
        reference=weakref.ref(payload)
        def factory():
            started.set()
            self.assertTrue(release.wait(2))
            return self.connect()
        writer=self.worker(factory,ready=False)
        self.addCleanup(release.set)
        self.assertTrue(started.wait(2))
        writer.submit('queued',lambda connection,owned=payload:self.fail('cancelled job ran'))
        del payload
        self.assertFalse(writer.close(0))
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(self.results(writer)[0].outcome,'cancelled')
        release.set()
        self.assertTrue(writer.stopped.wait(2))

    def test_factory_failure_reports_error_and_cancels_every_admitted_request(self):
        started,release=threading.Event(),threading.Event()
        def factory():
            started.set()
            self.assertTrue(release.wait(2))
            raise sqlite3.OperationalError('owned connection failure')
        writer=self.worker(factory,ready=False)
        self.addCleanup(release.set)
        self.assertTrue(started.wait(2))
        writer.submit('one',lambda connection:self.fail('failed factory job ran'))
        writer.submit('two',lambda connection:self.fail('failed factory job ran'))
        release.set()
        self.assertTrue(writer.stopped.wait(2))
        self.assertTrue(writer.ready.is_set())
        self.assertIn('owned connection failure',writer.error)
        self.assertTrue(all(result.outcome=='cancelled' for result in self.results(writer,2)))
        self.assertFalse(writer.submit('next',lambda connection:None))

    def test_final_close_cannot_block_zero_timeout_or_pretend_owner_has_stopped(self):
        closing,release=threading.Event(),threading.Event()
        class Connection(sqlite3.Connection):
            def close(inner):
                closing.set()
                self.assertTrue(release.wait(2))
                super().close()
        writer=self.worker(lambda:self.connect(Connection))
        self.addCleanup(release.set)
        writer.close(0)
        self.assertTrue(closing.wait(2))
        self.assertFalse(writer.close(0))
        self.assertFalse(writer.stopped.is_set())
        release.set()
        self.assertTrue(writer.stopped.wait(2))

    def test_rollback_journal_busy_commit_preserves_the_existing_reader_snapshot(self):
        self.assertEqual(self.connection.execute('PRAGMA journal_mode=DELETE').fetchone()[0],'delete')
        writer=self.worker()
        self.connection.execute('BEGIN')
        self.addCleanup(self.connection.rollback)
        before=self.snapshot()
        writer.submit('save',lambda connection:self.flag(connection,'saved'))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('locked',result.error)
        self.assertEqual(self.snapshot(),before)
        self.connection.rollback()
        self.assertEqual(self.snapshot(),before)

    def test_callbacks_cannot_end_the_transaction_and_receive_a_false_success(self):
        writer=self.worker()
        def operation(connection):
            self.flag(connection,'saved')
            connection.execute('COMMIT').close()
        writer.submit('ended',operation)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('cannot control transactions',result.error)
        self.assertEqual(self.connection.execute('SELECT saved FROM items ORDER BY position LIMIT 1').fetchone()[0],0)

    def test_returning_a_cursor_fails_and_rolls_back_without_cross_thread_handles(self):
        writer=self.worker()
        before=self.snapshot()
        def operation(connection):
            self.flag(connection,'saved')
            return connection.execute('SELECT 1')
        writer.submit('cursor',operation)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIn('materialized',result.error)
        self.assertEqual(self.snapshot(),before)

    def test_rejected_factory_modes_close_without_admitting_database_changes(self):
        for mode in (True,False):
            with self.subTest(autocommit=mode):
                def factory():
                    if hasattr(sqlite3,'LEGACY_TRANSACTION_CONTROL'):
                        return sqlite3.connect(self.path,autocommit=mode)
                    # Python 3.11 has no autocommit keyword. Exercise the
                    # rejected API shape without making the test require 3.12.
                    class Connection(sqlite3.Connection):
                        pass
                    connection=self.connect(Connection)
                    connection.autocommit=mode
                    return connection
                writer=self.worker(factory,ready=False)
                self.assertTrue(writer.stopped.wait(2))
                self.assertTrue(writer.connection_closed.is_set())
                self.assertIn('idle legacy-transaction',writer.error)
                self.assertFalse(writer.submit('next',lambda connection:None))

    def test_connection_without_the_python_312_autocommit_attribute_uses_legacy_semantics(self):
        class Connection(sqlite3.Connection):
            def __getattribute__(inner,name):
                if name=='autocommit':
                    raise AttributeError('emulated pre-3.12 API')
                return super().__getattribute__(name)
        writer=self.worker(lambda:self.connect(Connection))
        writer.submit('save',lambda connection:self.flag(connection,'saved'))
        self.assertEqual((self.results(writer)[0].outcome,self.connection.execute(
            'SELECT saved FROM items ORDER BY position LIMIT 1').fetchone()[0]),('committed',1))

    def test_failed_connection_close_is_not_reported_safe_for_lease_release(self):
        class Connection(sqlite3.Connection):
            def close(inner):
                super().close()  # Release the actual owned fixture handle.
                raise sqlite3.OperationalError('owned close uncertainty')
        writer=SerialWrites(lambda:self.connect(Connection))
        self.assertTrue(writer.ready.wait(2))
        self.assertFalse(writer.close(2))
        self.assertTrue(writer.stopped.is_set())
        self.assertFalse(writer.connection_closed.is_set())
        self.assertIn('close uncertainty',writer.error)

    def test_thread_start_failure_never_opens_a_connection(self):
        factory=mock.Mock(side_effect=AssertionError('factory ran'))
        with mock.patch.object(threading.Thread,'start',side_effect=RuntimeError('owned start failure')), \
             self.assertRaisesRegex(RuntimeError,'owned start failure'):
            SerialWrites(factory)
        factory.assert_not_called()

    def test_invalid_options_fail_before_threads_or_database_access(self):
        with mock.patch.object(threading.Thread,'start',side_effect=AssertionError('thread started')):
            for maximum in (0,-1,65,True,1.5):
                with self.subTest(maximum=maximum),self.assertRaises(ValueError):
                    SerialWrites(self.connect,max_pending=maximum)
            with self.assertRaises(ValueError):
                SerialWrites(None)
        writer=self.worker()
        for limit in (0,65,True,1.5):
            with self.subTest(limit=limit),self.assertRaises(ValueError):writer.poll(limit)
        for timeout in (-1,11,float('nan'),float('inf'),True,'1'):
            with self.subTest(timeout=timeout),self.assertRaises(ValueError):writer.close(timeout)


if __name__=='__main__':
    unittest.main()
