"""Owned read-only page handoffs must keep epochs, addresses and complete data."""
from array import array
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
import threading
import time
import unittest
from unittest import mock

import dashboard
from cache_lease import CacheBusy,CacheLease
from item_store import BodyStore,item_body
import metadata_pages
import queue_handoff
import queue_search
import queue_store
import test_shared_feed_links as shared
import test_cache_jobs as fixtures


class MetadataPagesTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.CacheJobTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.writer=self.case.writer()
        self.packet=self.case.run_job(self.writer,'initial',None).state.queue
        self.bodies=BodyStore(self.case.connection)
        self.addCleanup(self.bodies.close)
        self.store=dashboard.make_queue_store(self.case.connection,self.case.sources,self.bodies)
        self.addCleanup(self.store.close)
        self.frames=queue_handoff.ReaderFrames(self.store)
        self.case.connection.execute('PRAGMA query_only=ON').close()

    def reader(self,**kwargs):
        pages=metadata_pages.Pages(self.bodies.readonly_uri,self.store,dashboard.deduplicate_items,**kwargs)
        self.addCleanup(lambda:self.assertTrue(pages.close(3)))
        return pages

    def ensure(self,pages,rows,index=0,*,previous=None):
        with self.frames.frame(self.packet,self.packet.scope) as ready:
            self.assertTrue(ready)
            return pages.ensure(rows,index,20,self.packet,previous=previous)

    def ready(self,pages,rows,index=0,*,previous=None):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            value=self.ensure(pages,rows,index,previous=previous)
            self.assertFalse(value.error,value.error)
            if value.ready:return value
            pages.received.wait(.01)
        self.fail('owned metadata job did not settle')

    def logical(self,rows):
        return [[(member['title'],member['_source_id'],member['_item_id'],member['_read'],member['_saved'],
                  member['_body_ref'].digest,member.get('_finance_match'),member.get('_model_match'))
                 for member in row.get('_group_items',[row])] for row in rows]

    def test_main_thread_does_not_load_cold_pages_and_worker_reads_no_original_body(self):
        rows=self.store.rows(source_id='a')
        pages=self.reader()
        with self.frames.frame(self.packet,self.packet.scope):
            with self.assertRaises(queue_store.MetadataPending):rows[0]
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):
            actual=rows[:]
            self.assertEqual([row['title'] for row in actual],['First','Second'])
            self.assertEqual(item_body(actual[0]),'OWN_First_END')
        self.assertEqual(pages.failed,0)

    def test_all_queue_scopes_filters_and_duplicate_members_match_synchronous_oracle(self):
        scopes=[dict(source_id='a'),dict(source_id='a',raw=True),dict(source_id='mail'),dict(view='unread'),
                dict(view='today'),dict(view='saved'),dict(view='media'),dict(view='mail'),
                dict(view='topic:news')]
        # Use each actual topic key rather than a guessed display label.
        scopes[-1]={'view':dashboard.source_groups.TOPIC_PREFIX+'news'}
        pages=self.reader()
        for options in scopes:
            with self.subTest(options=options):
                rows=self.store.rows(**options)
                self.ready(pages,rows)
                with self.frames.frame(self.packet,self.packet.scope):
                    actual=rows[:]
                    with mock.patch.object(self.store,'require_cached',False):
                        self.store.invalidate(content=False)
                        expected=rows[:]
                    self.assertEqual(self.logical(actual),self.logical(expected))

    def test_sql_trace_contains_only_metadata_and_worker_never_writes(self):
        calls=[]
        def connect():
            connection=sqlite3.connect(self.bodies.readonly_uri,uri=True)
            connection.set_trace_callback(lambda sql:calls.append(sql))
            return connection
        pages=self.reader(connect=connect)
        self.ready(pages,self.store.rows(view='unread'))
        self.assertFalse(any('SELECT data ' in sql or sql.lstrip().upper().startswith(('INSERT','UPDATE','DELETE')) for sql in calls))
        self.assertTrue(any('BEGIN'==sql for sql in calls))
        self.assertTrue(any('ROLLBACK'==sql for sql in calls))

    def test_new_content_cannot_install_an_old_body_or_selection(self):
        rows=self.store.rows(source_id='a')
        pages=self.reader()
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):old=rows[0]
        updated=self.case.run_job(self.writer,'updated',self.case.command('a',[
            fixtures.post('Second','OWN_SECOND_NEW'),fixtures.post('First','OWN_FIRST_NEW')]))
        self.packet=updated.state.queue
        value=self.ready(pages,rows,previous=old)
        self.assertEqual(value.selected,1)
        with self.frames.frame(self.packet,self.packet.scope):
            self.assertEqual(rows[value.selected]['title'],'First')
            self.assertEqual(item_body(rows[value.selected]),'OWN_FIRST_NEW')

    def test_latest_request_replaces_cancelled_work_without_leaking_an_old_view(self):
        entered,release=threading.Event(),threading.Event()
        jobs=[]
        pages=None
        def prepare(connection,job):
            jobs.append(job.source_id)
            if len(jobs)==1:
                entered.set()
                self.assertTrue(release.wait(2))
            return pages._read(connection,job)
        pages=self.reader(prepare=prepare)
        self.ensure(pages,self.store.rows(source_id='a'))
        self.assertTrue(entered.wait(2))
        self.ensure(pages,self.store.rows(source_id='b'))
        local=self.store.rows(source_id='local')
        self.ensure(pages,local)
        release.set()
        self.ready(pages,local)
        self.assertEqual(jobs,['a','local'])
        self.assertGreaterEqual(pages.cancelled,1)

    def test_search_member_groups_and_own_bodies_keep_the_search_identity_order(self):
        with self.frames.frame(self.packet,self.packet.scope):
            ids=array('q',(row[0] for row in self.case.connection.execute("SELECT rowid FROM items WHERE source_id='a' ORDER BY position DESC")))
        rows=queue_search.MatchedRows(self.store.rows(source_id='a'),ids)
        pages=self.reader()
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):
            self.assertEqual([row['title'] for row in rows[:]],['Second','First'])
            self.assertEqual(item_body(rows[0]),'OWN_Second_END')

    def test_errors_are_latched_without_raw_exception_details_or_busy_retry(self):
        def failed(*args):raise ValueError('PRIVATE_FIXTURE_DETAILS')
        pages=self.reader(prepare=failed)
        rows=self.store.rows(source_id='a')
        self.ensure(pages,rows)
        self.assertTrue(pages.received.wait(2))
        for _ in range(5):
            value=self.ensure(pages,rows)
            self.assertFalse(value.ready)
            self.assertIn('unavailable',value.error)
            self.assertNotIn('PRIVATE',value.error)
        self.assertEqual(pages.started,1)

    def test_health_only_commit_can_reuse_unchanged_metadata(self):
        rows=self.store.rows(source_id='a')
        pages=self.reader()
        self.ready(pages,rows)
        started=pages.started
        self.packet=self.case.run_job(self.writer,'health',dashboard.cache_jobs.Failure('a','Owned failure','fixture')).state.queue
        self.ready(pages,rows)
        self.assertEqual(pages.started,started)

    def test_close_interrupts_owned_work_and_restores_synchronous_store_mode(self):
        pages=self.reader()
        self.ready(pages,self.store.rows(source_id='a'))
        self.assertTrue(self.store.require_cached)
        self.assertTrue(pages.close(3))
        self.assertTrue(pages.connection_closed.is_set())
        self.assertFalse(self.store.require_cached)
        self.assertFalse(pages.thread.is_alive())

    def test_navigation_within_one_requested_window_does_not_restart_the_job(self):
        self.packet=self.case.run_job(self.writer,'many',self.case.command('a',[
            fixtures.post(f'Post {index}') for index in range(100)])).state.queue
        entered,release=threading.Event(),threading.Event()
        pages=None
        def prepare(connection,job):
            entered.set()
            while not release.wait(.005):job.check()
            return pages._read(connection,job)
        pages=self.reader(prepare=prepare)
        rows=self.store.rows(source_id='a')
        self.ensure(pages,rows)
        self.assertTrue(entered.wait(1))
        for index in range(1,20):self.ensure(pages,rows,index)
        release.set()
        ready=self.ready(pages,rows,19)
        self.assertEqual(ready.selected,19)
        self.assertEqual(pages.started,1)
        with self.frames.frame(self.packet,self.packet.scope):self.assertEqual(rows[19]['title'],'Post 19')

    def test_shortened_warm_prefix_is_usable_without_loading_an_unneeded_tail(self):
        self.packet=self.case.run_job(self.writer,'many',self.case.command('a',[
            fixtures.post(f'Post {index}') for index in range(100)])).state.queue
        rows=self.store.rows(source_id='a')
        pages=self.reader()
        self.ready(pages,rows)
        started=pages.started
        with self.frames.frame(self.packet,self.packet.scope):
            stamp=(rows.token,0)
            values,charge=self.store._pages[stamp]
            self.store._pages[stamp]=values[:30],charge
            self.store._page_edges[stamp]=None
            self.store._page_loans.clear()
        self.assertTrue(self.ensure(pages,rows,5).ready)
        self.assertEqual(pages.started,started)

    def test_old_result_completed_before_a_commit_cannot_publish_after_the_commit(self):
        completed,release=threading.Event(),threading.Event()
        pages=None
        def prepare(connection,job):
            result=pages._read(connection,job)
            if not completed.is_set():
                completed.set()
                while not release.wait(.005):job.check()
            return result
        pages=self.reader(prepare=prepare)
        rows=self.store.rows(source_id='a')
        self.ensure(pages,rows)
        self.assertTrue(completed.wait(1))
        self.packet=self.case.run_job(self.writer,'new',self.case.command('a',[
            fixtures.post('First','OWN_FRESH_COMPLETE_END'),fixtures.post('Second')])).state.queue
        self.ensure(pages,rows)
        release.set()
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):
            self.assertEqual(item_body(rows[0]),'OWN_FRESH_COMPLETE_END')
        self.assertGreaterEqual(pages.cancelled,1)

    def test_oversized_complete_group_is_retained_only_as_the_current_window(self):
        self.packet=self.case.run_job(self.writer,'group',self.case.command('a',[
            fixtures.post(f'Version {index}',id=f'v{index}',url='https://fixture.invalid/shared')
            for index in range(150)])).state.queue
        self.store.max_bytes=1
        pages=self.reader()
        rows=self.store.rows(source_id='a')
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):
            group=next(row for row in rows if len(row.get('_group_items',()))==150)
            self.assertEqual(len(group['_group_items']),150)
            self.assertEqual(item_body(group['_group_items'][-1]),'OWN_Version 149_END')
        self.assertFalse(self.store._pages,'oversized group entered the persistent page cache')
        self.assertEqual(len(self.store._page_loans),1)
        self.ready(pages,self.store.rows(source_id='b'))
        self.assertEqual(len(self.store._page_loans),1)
        self.assertTrue(all(stamp[0][1]=='b' for stamp in self.store._page_loans))

    def test_matched_page_loader_runs_once_per_page_even_with_zero_worker_cache(self):
        self.packet=self.case.run_job(self.writer,'many',self.case.command('a',[
            fixtures.post(f'Post {index}') for index in range(64)])).state.queue
        with self.frames.frame(self.packet,self.packet.scope):
            ids=array('q',(row[0] for row in self.case.connection.execute("SELECT rowid FROM items WHERE source_id='a' ORDER BY position")))
        rows=queue_search.MatchedRows(self.store.rows(source_id='a'),ids)
        pages=self.reader()
        real=queue_search.MatchedRows.read_page
        calls=[]
        def read(inner,start):
            calls.append(start)
            return real(inner,start)
        with mock.patch.object(queue_search.MatchedRows,'read_page',read):self.ready(pages,rows)
        self.assertEqual(calls,[0])

    def test_duplicated_lease_pin_outlives_its_parent_until_the_reader_actually_closes(self):
        entered=threading.Event()
        def prepare(connection,job):
            entered.set()
            while not job.cancelled.wait(.005):pass
            job.check()
        with CacheLease(self.case.path) as lease:
            parent=lease.pin()
            child=parent.pin()
        parent.close()
        pages=self.reader(pin=child,prepare=prepare)
        self.ensure(pages,self.store.rows(source_id='a'))
        self.assertTrue(entered.wait(1))
        with self.assertRaises(CacheBusy):
            with CacheLease(self.case.path):pass
        self.assertTrue(pages.close(2))
        with CacheLease(self.case.path):pass
        with self.assertRaises(RuntimeError):child.pin()

    def test_initialization_failure_is_sanitized_and_releases_its_lease_pin(self):
        with CacheLease(self.case.path) as lease:pin=lease.pin()
        def connect():raise OSError('PRIVATE_OPEN_PATH')
        pages=self.reader(pin=pin,connect=connect)
        self.assertTrue(pages.stopped.wait(1))
        value=self.ensure(pages,self.store.rows(source_id='a'))
        self.assertIn('unavailable',value.error)
        self.assertNotIn('PRIVATE',value.error)
        self.assertIsNone(pin.fd)

    def test_installation_cannot_be_attempted_outside_a_matched_read_frame(self):
        pages=self.reader()
        rows=self.store.rows(source_id='a')
        with self.assertRaisesRegex(ValueError,'pinned read frame'):
            pages.ensure(rows,0,20,self.packet)
        self.assertEqual(pages.started,0)

    def test_shared_landing_page_bookmark_preserves_the_distinct_publisher_entry(self):
        items=shared.load(shared.feed())
        self.packet=self.case.run_job(self.writer,'entries',self.case.command('a',items)).state.queue
        rows=self.store.rows(source_id='a')
        pages=self.reader()
        self.ready(pages,rows)
        with self.frames.frame(self.packet,self.packet.scope):
            prior=next(row for row in rows if row.get('_feed_entry_key')==items[1]['_feed_entry_key'])
            original_id=prior['_item_id']
        self.packet=self.case.run_job(self.writer,'reordered',self.case.command('a',list(reversed(items)))).state.queue
        ready=self.ready(pages,rows,0,previous=prior)
        with self.frames.frame(self.packet,self.packet.scope):
            self.assertEqual(rows[ready.selected]['_item_id'],original_id)
            self.assertEqual(item_body(rows[ready.selected]),'OWN_BODY_1_END')


if __name__=='__main__':unittest.main()
