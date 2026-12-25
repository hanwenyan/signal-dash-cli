"""Queued source-count reuse against full count/expiry and body oracles."""
from contextlib import closing
from dataclasses import replace
import gc
import json
import math
import sqlite3
import threading
import unittest
from unittest import mock
import weakref

import cache_jobs
import cache_projection
from cache_snapshot import PreparedItems
import dashboard
from item_store import BodyStore, item_body
import queue_handoff as handoff
import queue_store
import test_cache_jobs as fixtures

post=fixtures.post


class SourceCountProofTests(unittest.TestCase):
    def fixture(self):
        case=fixtures.CacheJobTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def start(self,case,kind=sqlite3.Connection,owner=None):
        writer=case.writer(kind,owner=owner)
        result=case.run_job(writer,'initial',None,owner=owner)
        self.parity(case,result.state.queue)
        return writer,result.state.queue

    def rows(self,case,identity='a'):
        return [json.loads(row[0]) for row in case.connection.execute(
            'SELECT data FROM items WHERE source_id=? ORDER BY position,rowid',(identity,))]

    def parity(self,case,packet):
        scope=packet.scope
        self.assertEqual(packet.count_values(),queue_store.count_values(case.connection,
            scope.settings,scope.cutoff,include_filtered=scope.include_filtered))
        query=queue_store.plan(scope.settings,view='today',include_filtered=scope.include_filtered,cutoff=scope.cutoff)
        with closing(case.connection.execute(query.base+''' SELECT queue_until,MIN(queue_until=queue_time)
                FROM eligible WHERE is_local=0 AND queue_until IS NOT NULL
                GROUP BY queue_until ORDER BY queue_until LIMIT 1''',query.arguments)) as cursor:
            row=cursor.fetchone()
        self.assertEqual(packet.boundary,handoff.Boundary(row[0],bool(row[1])) if row else None)

    def refresh(self,case,writer,rows,identity='a',*,owner=None,view=None):
        with mock.patch.object(handoff,'_next_boundary',wraps=handoff._next_boundary) as full:
            command=(cache_jobs.Refresh.freeze(identity,dashboard.SourceRefresh(rows,request_key='fixture'))
                     if isinstance(rows,PreparedItems) else case.command(identity,rows,request_key='fixture'))
            result=case.run_job(writer,'refresh',command,owner=owner,view=view)
        self.parity(case,result.state.queue)
        return result,full.call_count

    def test_body_only_refresh_reuses_counts_but_invalidates_content_and_health(self):
        case=self.fixture()
        with case.connection:
            case.connection.execute("UPDATE items SET saved=1,read=1 WHERE source_id='a'")
        rows=self.rows(case)
        writer,before=self.start(case)
        rows[0]['body']='OWN_COMPLETE_NEW_BODY_END'
        result,calls=self.refresh(case,writer,rows)
        after=result.state.queue
        self.assertEqual(calls,0)
        self.assertIs(after.counts,before.counts)
        self.assertTrue(result.value.applied.value)
        self.assertGreater(after.mark.content_revision,before.mark.content_revision)
        self.assertEqual(case.health(result.state,'a')['_request_key'],'fixture')
        self.assertIsNone(after.read_change)
        self.assertEqual(self.rows(case)[0]['body'],rows[0]['body'])

    def test_order_change_refreshes_the_reader_page_and_keeps_own_body(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,before=self.start(case)
        with closing(BodyStore(case.connection)) as bodies, \
                closing(dashboard.make_queue_store(case.connection,case.sources,bodies)) as store:
            case.connection.execute('PRAGMA query_only=ON').close()
            frames=handoff.ReaderFrames(store)
            source=store.rows(source_id='a')
            with frames.frame(before,before.scope) as ready:
                self.assertTrue(ready)
                old=source[0]
                self.assertEqual(old['title'],'First')
                self.assertIn('First',item_body(old))
            rows.reverse()
            rows[0]['body']='OWN_SECOND_REFRESHED_END'
            result,calls=self.refresh(case,writer,rows)
            self.assertEqual(calls,0)
            self.assertIs(result.state.queue.counts,before.counts)
            with frames.frame(result.state.queue,result.state.queue.scope) as ready:
                self.assertTrue(ready)
                current=source[0]
                self.assertIsNot(current,old)
                self.assertEqual(current['title'],'Second')
                self.assertEqual(item_body(current),'OWN_SECOND_REFRESHED_END')
            self.assertFalse(case.connection.in_transaction)

    def test_source_content_breaks_the_read_only_page_reuse_chain(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        read=case.run_job(writer,'read',case.freeze('a','read'))
        self.assertIsNotNone(read.state.queue.read_change)
        rows[0]['body']='OWN_NEW_AFTER_READ'
        result,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,0)
        self.assertIsNone(result.state.queue.read_change)

    def test_duplicate_incoming_ids_use_the_last_complete_projection(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'mail',[post(f'Other {number}') for number in range(3)])
        rows=self.rows(case)
        writer,_=self.start(case)
        prepared=dashboard.prepare_cache_items('a',rows)
        earlier=dashboard.prepare_cache_items('a',[{**rows[0],'title':'Earlier overwritten title'}]).rows[0]
        prepared=replace(prepared,rows=(earlier._replace(identity=prepared.rows[0].identity),*prepared.rows))
        self.assertEqual(prepared.rows[0].identity,prepared.rows[1].identity)
        document=handoff._source_document(prepared)
        self.assertEqual(len(json.loads(document)),2)
        result,calls=self.refresh(case,writer,prepared)
        self.assertEqual(calls,0)
        self.assertEqual(self.rows(case)[0]['title'],'First')

    def test_reopened_publisher_note_recounts_instead_of_hiding_unread_change(self):
        case=self.fixture()
        with case.connection:case.connection.execute("UPDATE items SET read=1 WHERE source_id='b'")
        writer,before=self.start(case)
        result,calls=self.refresh(case,writer,[fixtures.note('OWN_CHANGED_NOTE')],'b')
        self.assertEqual(calls,1)
        self.assertNotEqual(before.counts,result.state.queue.counts)
        self.assertEqual(case.connection.execute("SELECT read FROM items WHERE source_id='b'").fetchone()[0],0)

    def test_new_rows_recount(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        result,calls=self.refresh(case,writer,[*rows,post('New own record')])
        self.assertEqual(calls,1)
        self.assertEqual(result.state.queue.count_values()[0]['a'][0],3)

    def test_removed_snapshot_rows_recount_and_are_not_kept_by_the_hint(self):
        case=self.fixture()
        writer,_=self.start(case)
        result,calls=self.refresh(case,writer,[],'mail')
        self.assertEqual(calls,1)
        self.assertEqual(result.state.queue.count_values()[0].get('mail',(0,))[0],0)

    def test_omitted_retained_feed_history_is_not_a_complete_source_certificate(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        result,calls=self.refresh(case,writer,rows[:1])
        self.assertEqual(calls,1)
        self.assertEqual(result.state.queue.count_values()[0]['a'][0],2)

    def test_every_count_relevant_metadata_change_recounts(self):
        for field,value in (('title','Different title'),('published','2026-10-16T01:00:00Z'),
                ('url','https://fixture.invalid/new-canonical'),('author','configured'),
                ('categories','["New category"]'),('image','https://fixture.invalid/own.png')):
            with self.subTest(field=field):
                case=self.fixture()
                rows=self.rows(case)
                writer,_=self.start(case)
                rows[0][field]=value
                _,calls=self.refresh(case,writer,rows)
                self.assertEqual(calls,1)

    def test_expired_forecast_and_changed_filter_scope_cannot_reuse_counts(self):
        for changed_view in (cache_jobs.View(False,100000),cache_jobs.View(True,0)):
            with self.subTest(view=changed_view):
                case=self.fixture()
                rows=self.rows(case)
                rows[0]['published']='1970-01-01T00:00:01Z'
                dashboard.cache_items(case.connection,'a',rows,30)
                writer,_=self.start(case)
                rows[0]['body']='OWN_CHANGED'
                _,calls=self.refresh(case,writer,rows,view=changed_view)
                self.assertEqual(calls,1)

    def test_metadata_proof_budget_is_not_a_content_truncation_limit(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        rows[0]['body']='OWN_'+('long body '*150000)+'_END'
        with mock.patch.object(handoff,'SOURCE_PROOF_BYTES',64):
            _,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)
        self.assertEqual(self.rows(case)[0]['body'],rows[0]['body'])

    def test_large_original_bodies_do_not_enter_the_metadata_certificate(self):
        case=self.fixture()
        rows=self.rows(case)
        rows[0]['body']='OWN_'+('large '*200000)+'_END'
        prepared=dashboard.prepare_cache_items('a',rows)
        document=handoff._source_document(prepared)
        self.assertLess(len(document),2048)
        self.assertNotIn(rows[0]['body'][:100],document)
        self.assertIsNotNone(handoff._source_flags(case.connection,'a',document))

    def test_native_proof_does_not_read_original_article_json_or_summaries(self):
        case=self.fixture()
        prepared=dashboard.prepare_cache_items('a',self.rows(case))
        def authorize(action,table,column,*args):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'} else sqlite3.SQLITE_OK
        case.connection.set_authorizer(authorize)
        try:self.assertIsNotNone(handoff._source_flags(case.connection,'a',handoff._source_document(prepared)))
        finally:case.connection.set_authorizer(None)

    def test_adjacent_real_dates_cannot_be_rounded_into_a_false_match(self):
        case=self.fixture()
        rows=self.rows(case)
        rows[0]['published']='2026-10-16T01:00:00.123456Z'
        dashboard.cache_items(case.connection,'a',rows,30)
        prepared=dashboard.prepare_cache_items('a',rows)
        document=handoff._source_document(prepared)
        self.assertIsNotNone(handoff._source_flags(case.connection,'a',document))
        value=case.connection.execute("SELECT queue_time FROM items WHERE source_id='a' ORDER BY position LIMIT 1").fetchone()[0]
        with case.connection:case.connection.execute("UPDATE items SET queue_time=? WHERE source_id='a' AND item_id=?",
            (math.nextafter(value,math.inf),prepared.rows[0].identity))
        self.assertIsNone(handoff._source_flags(case.connection,'a',document))

    def test_noninteger_legacy_flags_use_the_complete_fallback(self):
        case=self.fixture()
        with case.connection:case.connection.execute("UPDATE items SET read=.5 WHERE source_id='a'")
        rows=self.rows(case)
        writer,_=self.start(case)
        _,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)

    def test_custom_main_trigger_can_change_other_sources_and_forces_recount(self):
        case=self.fixture()
        case.connection.execute("""CREATE TRIGGER fixture_cross_source AFTER UPDATE OF data ON items
            WHEN NEW.source_id='a' BEGIN UPDATE items SET hidden=1 WHERE source_id='mail'; END""")
        writer,_=self.start(case)
        rows=self.rows(case)
        rows[0]['body']='OWN_DIFFERENT'
        result,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)
        self.assertEqual(case.connection.execute("SELECT hidden FROM items WHERE source_id='mail'").fetchone()[0],1)
        self.assertTrue(case.connection.execute("SELECT name FROM sqlite_master WHERE name='fixture_cross_source'").fetchone())

    def test_custom_temp_trigger_also_forces_complete_recount(self):
        case=self.fixture()
        class Connection(sqlite3.Connection):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                self.execute("""CREATE TEMP TRIGGER fixture_temp AFTER UPDATE OF data ON main.items
                    WHEN NEW.source_id='a' BEGIN UPDATE items SET hidden=1 WHERE source_id='mail'; END""")
        writer,_=self.start(case,Connection)
        rows=self.rows(case)
        rows[0]['body']='OWN_DIFFERENT'
        _,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)

    def test_missing_or_changed_owned_triggers_are_not_repaired_by_a_count_hint(self):
        for changed in (False,True):
            case=self.fixture()
            case.connection.execute('DROP TRIGGER invalidate_feed_digest_update')
            if changed:case.connection.execute('CREATE TRIGGER invalidate_feed_digest_update AFTER UPDATE ON items BEGIN SELECT 1; END')
            self.assertFalse(cache_projection.source_triggers_known(case.connection))
            rows=self.rows(case)
            writer,_=self.start(case)
            _,calls=self.refresh(case,writer,rows)
            self.assertEqual(calls,1)
            actual=case.connection.execute("SELECT sql FROM sqlite_master WHERE name='invalidate_feed_digest_update'").fetchone()
            self.assertEqual(bool(actual),changed)

    def test_before_and_after_proof_errors_keep_the_valid_content_and_full_fallback(self):
        for fail_at in (1,2):
            with self.subTest(call=fail_at):
                case=self.fixture()
                rows=self.rows(case)
                rows[0]['body']='OWN_SUCCESSFUL_CONTENT'
                writer,_=self.start(case)
                original=handoff._source_flags
                seen=[]
                def fail(*args):
                    seen.append(1)
                    if len(seen)==fail_at:raise sqlite3.OperationalError('Owned optional certificate unavailable')
                    return original(*args)
                with mock.patch.object(handoff,'_source_flags',fail):
                    _,calls=self.refresh(case,writer,rows)
                self.assertEqual(calls,1)
                self.assertEqual(self.rows(case)[0]['body'],rows[0]['body'])

    def capture_proofs(self):
        references=[]
        original=handoff.Collector.before_source
        def capture(*args,**kwargs):
            value=original(*args,**kwargs)
            if value is not None:references.append(weakref.ref(value))
            return value
        return references,mock.patch.object(handoff.Collector,'before_source',capture)

    def test_successful_collection_releases_the_temporary_proof(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        references,patch=self.capture_proofs()
        with patch:self.refresh(case,writer,rows)
        gc.collect()
        self.assertEqual(len(references),1)
        self.assertIsNone(references[0]())

    def test_failed_collection_releases_proof_and_observe_recovers_committed_content(self):
        case=self.fixture()
        rows=self.rows(case)
        rows[0]['body']='OWN_COMMITTED_WITHOUT_PACKET'
        owner=cache_jobs.Jobs(case.catalog,case.helpers)
        writer,_=self.start(case,owner=owner)
        references,patch=self.capture_proofs()
        with patch,mock.patch.object(cache_jobs.Jobs,'collect',side_effect=sqlite3.OperationalError('Owned collection failure')):
            self.assertTrue(owner.submit(writer,'failed-collect',case.command('a',rows),case.view))
            result=case.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertTrue(result.state_error)
        gc.collect()
        self.assertEqual(len(references),1)
        self.assertIsNone(references[0]())
        recovered=case.run_job(writer,'recover',None,owner=owner)
        self.parity(case,recovered.state.queue)
        self.assertEqual(self.rows(case)[0]['body'],rows[0]['body'])

    def test_failed_import_releases_proof_without_retaining_uncommitted_content(self):
        case=self.fixture()
        rows=self.rows(case)
        def failed(connection,source,update):
            dashboard.commit_source_refresh(connection,source,update)
            raise ValueError('Owned import rollback')
        owner=cache_jobs.Jobs(case.catalog,replace(case.helpers,commit_refresh=failed))
        writer,_=self.start(case,owner=owner)
        references,patch=self.capture_proofs()
        changed=[{**rows[0],'body':'OWN_UNCOMMITTED'},rows[1]]
        with patch:result,_=self.refresh(case,writer,changed,owner=owner)
        self.assertFalse(result.value.applied.value)
        self.assertEqual(self.rows(case),rows)
        gc.collect()
        self.assertEqual(len(references),1)
        self.assertIsNone(references[0]())

    def test_uncertain_commit_releases_proof_even_without_a_collection_callback(self):
        case=self.fixture()
        rows=self.rows(case)
        armed=threading.Event()
        class Connection(sqlite3.Connection):
            def commit(self):
                if armed.is_set():
                    super().rollback()
                    raise sqlite3.OperationalError('Owned failed commit after transaction ended')
                super().commit()
        writer,_=self.start(case,Connection)
        references,patch=self.capture_proofs()
        armed.set()
        with patch:
            self.assertTrue(case.owner.submit(writer,'unknown',case.command('a',rows),case.view))
            result=case.results(writer)[0]
        self.assertEqual(result.outcome,'unknown')
        self.assertIsNone(result.state)
        self.assertTrue(writer.stopped.wait(2))
        gc.collect()
        self.assertEqual(len(references),1)
        self.assertIsNone(references[0]())

    def test_scoped_native_work_does_not_grow_with_unrelated_source_history(self):
        work=[]
        for size in (100,2100):
            case=self.fixture()
            dashboard.cache_items(case.connection,'mail',[post(f'Other {number}') for number in range(size)],30)
            steps=[]
            class Connection(sqlite3.Connection):
                def __init__(self,*args,**kwargs):
                    super().__init__(*args,**kwargs)
                    self.set_progress_handler(lambda:steps.append(1) or 0,100)
            writer,_=self.start(case,Connection)
            steps.clear()
            _,calls=self.refresh(case,writer,self.rows(case))
            self.assertEqual(calls,0)
            work.append(len(steps))
        self.assertLessEqual(work[1],2*work[0]+10,work)

    def test_unsupported_native_json_ordering_uses_the_full_compatible_path(self):
        case=self.fixture()
        rows=self.rows(case)
        writer,_=self.start(case)
        with mock.patch.object(handoff.sqlite3,'sqlite_version_info',(3,43,0)):
            _,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)

    def test_large_source_ratio_skips_the_extra_proof_work(self):
        case=self.fixture()
        rows=[post(f'A record {number}') for number in range(5)]
        dashboard.cache_items(case.connection,'a',rows,30)
        writer,_=self.start(case)
        with mock.patch.object(handoff,'_source_flags',wraps=handoff._source_flags) as prove:
            _,calls=self.refresh(case,writer,rows)
        self.assertEqual(calls,1)
        prove.assert_not_called()

    def test_proof_requires_its_exact_preceding_snapshot_content_commit_and_policy(self):
        case=self.fixture()
        writer,before=self.start(case)
        document=handoff._source_document(dashboard.prepare_cache_items('a',self.rows(case)))
        proof=handoff.SourceProof(before,before.scope,'a',document,handoff._source_flags(case.connection,'a',document))
        collector=handoff.Collector()
        collector._last=before
        mark=replace(before.mark,revision=before.mark.revision+1,
            items_revision=before.mark.revision+1,content_revision=before.mark.revision+1)
        for changed,scope in ((replace(mark,session='0'*32),before.scope),
                (replace(mark,revision=mark.revision+1),before.scope),
                (replace(mark,content_revision=before.mark.content_revision),before.scope),
                (mark,replace(before.scope,include_filtered=True)),
                (mark,replace(before.scope,cutoff=-1))):
            with self.subTest(mark=changed,scope=scope),mock.patch.object(handoff,'_source_flags') as check:
                self.assertFalse(collector._same_source_counts(case.connection,changed,scope,proof))
                check.assert_not_called()
        collector._last=replace(before)
        with mock.patch.object(handoff,'_source_flags') as check:
            self.assertFalse(collector._same_source_counts(case.connection,mark,before.scope,proof))
            check.assert_not_called()


if __name__=='__main__':unittest.main()
