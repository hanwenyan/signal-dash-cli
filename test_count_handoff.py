"""Targeted count/read-page handoff: owned SQL, full independent count oracle."""
from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest
from unittest import mock

import cache_jobs
import dashboard
import flag_writes
from item_store import BodyStore
import queue_handoff
import queue_store
import test_cache_jobs as fixtures
from test_dashboard import TODAY_FIXTURE_DAY

post=fixtures.post


class CountHandoffTests(unittest.TestCase):
    def fixture(self):
        value=fixtures.CacheJobTests()
        value.setUp()
        self.addCleanup(value.doCleanups)
        return value

    def parity(self,case,result):
        packet=result.state.queue
        self.assertEqual(packet.count_values(),queue_store.count_values(case.connection,
            packet.scope.settings,packet.scope.cutoff,include_filtered=packet.scope.include_filtered))

    def test_all_flag_deltas_include_duplicate_peers_filters_and_finance_matches(self):
        case=self.fixture()
        shared='https://fixture.invalid/shared'
        dashboard.cache_items(case.connection,'a',[post('Shared',url=shared),post('Configured',author='configured')],30)
        dashboard.cache_items(case.connection,'b',[post('Company raises $2B',url=shared),post('Independent')],30)
        writer=case.writer()
        case.run_job(writer,'initial',None)
        original=queue_store.count_values
        for number,(flag,value) in enumerate((('read',True),('read',False),('saved',True),('saved',False),
                                               ('hidden',True),('hidden',False))):
            for mode in (False,True):
                view=cache_jobs.View(mode,0)
                case.run_job(writer,f'view-{number}-{mode}',None,view=view)
                command=case.freeze('a',flag,value)
                calls=[]
                def count(*args,**kwargs):
                    calls.append(args[3] if len(args)>3 else '')
                    return original(*args,**kwargs)
                with mock.patch.object(queue_store,'count_values',count):
                    result=case.run_job(writer,f'flag-{number}-{mode}',command,view=view)
                self.assertTrue(result.value.applied.value)
                self.assertEqual(len(calls),2,calls)
                self.assertTrue(all('i.rowid IN' in query for query in calls))
                self.parity(case,result)

    def test_count_hint_failure_before_write_keeps_the_flag_and_full_recount_fallback(self):
        case=self.fixture()
        writer=case.writer()
        case.run_job(writer,'initial',None)
        original=queue_store.count_values
        def fail_scoped(*args,**kwargs):
            if len(args)>3 and args[3]:raise sqlite3.OperationalError('owned badge hint unavailable')
            return original(*args,**kwargs)
        with mock.patch.object(queue_store,'count_values',fail_scoped):
            result=case.run_job(writer,'save',case.freeze('a','saved'))
        self.assertEqual(case.connection.execute("SELECT SUM(saved) FROM items WHERE source_id='a'").fetchone()[0],1)
        self.parity(case,result)

    def test_failed_postcommit_delta_is_not_reported_as_a_failed_save_or_replayed(self):
        case=self.fixture()
        writer=case.writer()
        case.run_job(writer,'initial',None)
        original=queue_store.count_values
        calls=[]
        def fail_second(*args,**kwargs):
            if len(args)>3 and args[3]:
                calls.append(1)
                if len(calls)==2:raise sqlite3.OperationalError('owned postcommit count failure')
            return original(*args,**kwargs)
        # Keep this fault after commit, not in optional preparation/fallback.
        with mock.patch.object(case.owner,'prepare',lambda *args,**kwargs:None), \
             mock.patch.object(queue_store,'count_values',fail_second):
            self.assertTrue(case.owner.submit(writer,'save',case.freeze('a','saved'),case.view))
            result=case.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertIsNone(result.state)
        self.assertTrue(result.state_error)
        self.assertTrue(result.value.applied.value)
        recovered=case.run_job(writer,'observe',None)
        self.assertEqual(recovered.state.queue.mark.revision,result.value.applied.mark.revision)
        self.parity(case,recovered)
        self.assertEqual(case.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],1)

    def test_clock_boundary_or_rollback_discards_a_stale_delta(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'a',[post('Boundary',published='2026-10-16T00:00:01Z')],30)
        cutoff=dashboard.timestamp_seconds('2026-10-16T00:00:00Z')
        writer=case.writer()
        case.run_job(writer,'initial',None,view=cache_jobs.View(False,cutoff))
        original=queue_store.count_values
        for number,later in enumerate((cutoff+2,cutoff-1)):
            calls=[]
            def count(*args,**kwargs):
                calls.append(args[3] if len(args)>3 else '')
                return original(*args,**kwargs)
            with mock.patch.object(queue_store,'count_values',count):
                result=case.run_job(writer,f'clock-{number}',case.freeze('a','read',bool(number)),
                                    view=cache_jobs.View(False,later))
            self.assertEqual(calls,[''])
            self.parity(case,result)

    def test_skipped_read_receipts_keep_nonunread_pages_without_loading_article_json(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'a',[post(title,published=TODAY_FIXTURE_DAY)
                                                   for title in ('First','Second','Third')],30)
        writer=case.writer()
        initial=case.run_job(writer,'initial',None)
        with closing(BodyStore(case.connection)) as bodies, \
             closing(dashboard.make_queue_store(case.connection,case.sources,bodies)) as store:
            case.connection.execute('PRAGMA query_only=ON').close()
            frames=queue_handoff.ReaderFrames(store)
            source,today=store.rows(source_id='a'),store.rows(view='today')
            with frames.frame(initial.state.queue,initial.state.queue.scope) as ready:
                self.assertTrue(ready)
                first,second,third=source[0],source[1],source[2]
                today_first=today[0]
            for number,item in enumerate((first,second)):
                current=case.run_job(writer,f'read-{number}',flag_writes.freeze('a',item,'read',True,dashboard.item_id))
                self.parity(case,current)
            self.assertEqual(current.state.queue.read_change.base,initial.state.queue.mark)
            before=store.cache_stats()['decoded_rows']
            def deny_body(action,table,column,*args):
                return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'} else sqlite3.SQLITE_OK
            case.connection.set_authorizer(deny_body)
            try:
                with frames.frame(current.state.queue,current.state.queue.scope) as ready:
                    self.assertTrue(ready)
                    self.assertIs(source[0],first)
                    self.assertIs(source[1],second)
                    self.assertIs(source[2],third)
                    self.assertIs(today[0],today_first)
                    self.assertEqual((first['_read'],second['_read'],third['_read']),('1','1','0'))
                    self.assertEqual(store.counts(),store._count_values())
            finally:case.connection.set_authorizer(None)
            self.assertEqual(store.cache_stats()['decoded_rows'],before)
            self.assertFalse(case.connection.in_transaction)

    def test_nonread_flag_breaks_the_read_chain_and_cannot_keep_old_filtered_pages(self):
        case=self.fixture()
        writer=case.writer()
        case.run_job(writer,'initial',None)
        read=case.run_job(writer,'read',case.freeze('a','read'))
        self.assertIsNotNone(read.state.queue.read_change)
        saved=case.run_job(writer,'save',case.freeze('a','saved'))
        self.assertIsNone(saved.state.queue.read_change)
        self.parity(case,saved)
        unread=case.run_job(writer,'unread',case.freeze('a','read',False))
        self.assertIsNone(unread.state.queue.read_change)
        self.parity(case,unread)

    def test_targeted_native_work_does_not_scale_with_unrelated_archive(self):
        work=[]
        for size in (100,2100):
            case=self.fixture()
            dashboard.cache_items(case.connection,'mail',[post(f'Unrelated {index}') for index in range(size)],30)
            steps=[]
            class Connection(sqlite3.Connection):
                def __init__(inner,*args,**kwargs):
                    super().__init__(*args,**kwargs)
                    inner.set_progress_handler(lambda:steps.append(1) or 0,100)
            writer=case.writer(Connection)
            case.run_job(writer,'initial',None)
            command=case.freeze('a','read')
            steps.clear()
            result=case.run_job(writer,'read',command)
            work.append(len(steps))
            self.parity(case,result)
            self.assertTrue(writer.close(2))
        self.assertLessEqual(work[1],work[0]*1.5+40,work)

    def test_read_address_chain_is_bounded_and_rejects_mutable_or_foreign_epoch_hints(self):
        mark=queue_handoff.Mark('a'*32,1,1,0)
        with self.assertRaises(ValueError):queue_handoff.ReadChange(mark,[('a','id')])
        with self.assertRaises(ValueError):queue_handoff.ReadChange(mark,(('a','A'*20000),))
        case=self.fixture()
        writer=case.writer()
        initial=case.run_job(writer,'initial',None).state.queue
        with self.assertRaises(ValueError):replace(initial,read_change=queue_handoff.ReadChange(mark,(('a','id'),)))


if __name__=='__main__':unittest.main()
