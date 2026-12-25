"""All mutation plans share one owned writer; no production UI activation."""
from contextlib import closing
import copy
from dataclasses import FrozenInstanceError, replace
import gc
import hashlib
import json
from pathlib import Path
import pickle
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import weakref

import author_mutes
import cache_jobs as jobs
from cache_snapshot import PreparedRow
from cache_writer import SerialWrites
import dashboard
import flag_writes
from item_store import BodyReference, BodyStore, item_body
import queue_handoff


def post(title,body=None,**fields):
    return {'title':title,'body':body or 'OWN_'+title+'_END','url':'https://fixture.invalid/'+title,**fields}


def note(body):
    return {**post('Note',body),'id':'owned:note','_kind':'release-note',
            '_note_digest':hashlib.sha256(body.encode()).hexdigest()}


class CacheJobTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-all-write-jobs-')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'owned.sqlite3'
        self.connection=dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources=[
            {'id':'a','title':'A','type':'rss','url':'https://www.reddit.com/r/owned/.rss',
             'group':'News','exclude_authors':'["configured"]'},
            {'id':'b','title':'B','type':'index','group':'AI labs & APIs'},
            {'id':'mail','title':'Mail','type':'gmail','query':'PRIVATE_QUERY','credentials':'PRIVATE_PATH'},
            {'id':'local','title':'Local','type':'local','path':'PRIVATE_MEDIA'},
        ]
        dashboard.cache_items(self.connection,'a',[post('First',author='person'),post('Second',author='other')],30,
            dashboard.SourceRefresh(None,'initial','old-tag',feed_digest='old-digest'))
        dashboard.cache_items(self.connection,'b',[note('OWN_OLD_NOTE')],30)
        dashboard.cache_items(self.connection,'mail',[post('Message')])
        dashboard.cache_items(self.connection,'local',[post('Local')])
        self.settings=dashboard.queue_store.policies(self.sources,dashboard.filter_values)
        self.catalog=jobs.Catalog.freeze(self.sources,self.settings,dashboard.filter_values)
        self.helpers=jobs.Helpers(dashboard.commit_source_refresh,dashboard.SourceRefresh,
                                  dashboard.record_source_error,dashboard.load_source_state)
        self.owner=jobs.Jobs(self.catalog,self.helpers)
        self.view=jobs.View(False,0)
        self.original_sources=copy.deepcopy(self.sources)

    def writer(self,kind=sqlite3.Connection,owner=None):
        owner=owner or self.owner
        def factory():
            connection=sqlite3.connect(self.path,timeout=.02,factory=kind)
            connection.execute('PRAGMA synchronous=FULL').close()
            connection.execute('PRAGMA wal_autocheckpoint=1000').close()
            try:owner.start(connection)
            except BaseException:
                connection.close()
                raise
            return connection
        writer=SerialWrites(factory)
        self.addCleanup(lambda:self.assertTrue(writer.close(2),'owned writer did not close'))
        self.assertTrue(writer.ready.wait(2))
        self.assertFalse(writer.error)
        return writer

    def results(self,writer,count=1):
        result=[]
        deadline=time.monotonic()+3
        while len(result)<count and time.monotonic()<deadline:
            result.extend(writer.poll(64))
            if len(result)<count:threading.Event().wait(.001)
        self.assertEqual(len(result),count)
        return result

    def run_job(self,writer,key,command,*,owner=None,view=None):
        self.assertTrue((owner or self.owner).submit(writer,key,command,view or self.view))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'committed',result)
        self.assertFalse(result.state_error,result)
        return result

    def command(self,identity,items,**state):
        prepared=dashboard.prepare_cache_items(identity,items) if items is not None else None
        return jobs.Refresh.freeze(identity,dashboard.SourceRefresh(prepared,**state))

    def freeze(self,identity,flag,value=True,index=0):
        item=dashboard.cached_items(self.connection,identity)[index]
        return flag_writes.freeze(identity,item,flag,value,dashboard.item_id)

    def rows(self):return self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()

    def health(self,state,identity):return dict(dict(state.sources)[identity])

    def test_complete_unchanged_and_failed_refreshes_preserve_health_dates_and_flags(self):
        writer=self.writer()
        saved=self.freeze('a','saved')
        self.run_job(writer,'save',saved)
        fresh=self.command('a',[post('First','OWN_CHANGED_END',author='person')],request_key='new',etag='new-tag',feed_digest='new-digest')
        result=self.run_job(writer,'refresh',fresh)
        self.assertTrue(result.value.applied.value)
        self.assertEqual(self.health(result.state,'a')['_feed_digest'],'new-digest')
        self.assertEqual(self.health(result.state,'a')['_etag'],'new-tag')
        before=self.rows()
        unchanged=self.command('a',None,request_key='new',etag='304-tag',feed_digest='new-digest')
        checked=self.run_job(writer,'304',unchanged)
        self.assertFalse(checked.value.applied.value)
        self.assertEqual(checked.value.applied.mark.items_revision,result.value.applied.mark.items_revision)
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.health(checked.state,'a')['_etag'],'304-tag')
        failure=self.run_job(writer,'error',jobs.Failure('a','Owned fetch failed','attempt'))
        self.assertEqual(self.health(failure.state,'a')['_error'],'Owned fetch failed')
        self.assertEqual(self.health(failure.state,'a')['_etag'],'304-tag')
        self.assertEqual(self.health(failure.state,'a')['_failures'],'1')
        self.assertEqual(self.sources,self.original_sources)

    def test_article_cache_is_committed_and_handed_back_for_changed_and_unchanged_sources(self):
        writer=self.writer()
        fresh=self.command('b',[post('Indirect announcement')],feed_digest='article-snapshot',
                           finance_articles='{"version":"1","entries":[]}')
        result=self.run_job(writer,'article-refresh',fresh)
        self.assertEqual(self.health(result.state,'b')['_finance_articles'],fresh.finance_articles)
        before=self.rows()
        unchanged=self.command('b',None,feed_digest='article-snapshot',
                               finance_articles='{"version":"1","entries":[],"fixture":"next"}')
        result=self.run_job(writer,'article-unchanged',unchanged)
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.health(result.state,'b')['_finance_articles'],unchanged.finance_articles)

    def test_source_failure_after_a_successful_helper_rolls_back_content_then_records_error(self):
        def fail_after_cache(connection,source,update):
            dashboard.commit_source_refresh(connection,source,update)
            raise ValueError('PRIVATE_BODY_MUST_NOT_ESCAPE')
        owner=jobs.Jobs(self.catalog,replace(self.helpers,commit_refresh=fail_after_cache))
        writer=self.writer(owner=owner)
        before=self.rows()
        old_article_cache=self.connection.execute("SELECT finance_articles FROM source_state WHERE source_id='a'").fetchone()
        result=self.run_job(writer,'bad',self.command('a',[post('First','OWN_UNCOMMITTED')],
                                                    finance_articles='OWN_UNCOMMITTED_ARTICLE_CACHE'),owner=owner)
        self.assertFalse(result.value.applied.value)
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.connection.execute("SELECT finance_articles FROM source_state WHERE source_id='a'").fetchone(),
                         old_article_cache)
        self.assertTrue(self.health(result.state,'a')['_error'])
        self.assertNotIn('PRIVATE_',repr(result))
        self.assertEqual(result.value.applied.mark.items_revision,0)

    def test_error_record_failure_cannot_retain_partial_source_content_or_false_health(self):
        def fail_after_cache(connection,source,update):
            dashboard.commit_source_refresh(connection,source,update)
            raise ValueError('PRIVATE_CONTENT')
        def fail_error(*args):raise sqlite3.OperationalError('PRIVATE_STATUS_DETAILS')
        owner=jobs.Jobs(self.catalog,replace(self.helpers,commit_refresh=fail_after_cache,record_error=fail_error))
        writer=self.writer(owner=owner)
        before=self.rows()
        health=self.connection.execute('SELECT * FROM source_state').fetchall()
        self.assertTrue(owner.submit(writer,'bad',self.command('a',[post('First','OWN_BAD')]),self.view))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertNotIn('PRIVATE_',repr(result))
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(),health)

    def test_one_fifo_handles_source_read_save_hide_undo_and_author_preferences(self):
        writer=self.writer()
        old_read=self.freeze('b','read')
        old_saved=self.freeze('a','saved')
        self.run_job(writer,'new-note',self.command('b',[note('OWN_NEW_NOTE')]))
        self.assertFalse(self.run_job(writer,'old-read',old_read).value.applied.value)
        self.run_job(writer,'save',old_saved)
        hidden=self.run_job(writer,'hide',self.freeze('a','hidden'))
        self.assertTrue(hidden.value.effect.targets)
        restored=self.run_job(writer,'undo',jobs.Undo(hidden.value.effect.targets))
        self.assertEqual(restored.value.effect.count,1)
        self.assertEqual(restored.value.effect.sources,('a',))
        muted=self.run_job(writer,'mute',jobs.Author('a','person',True))
        self.assertEqual(dict(muted.state.mutes)['a'],('person',))
        self.assertEqual(muted.state.queue.scope.settings[0].authors,('configured','person'))
        self.assertEqual(muted.state.queue.count_values()[0]['a'],(2,2,2,0))  # Saved exception survives mute.
        self.assertEqual(self.sources,self.original_sources)

    def test_unsaved_author_filter_changes_counts_without_moving_sources_or_flags(self):
        writer=self.writer()
        before=self.connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items').fetchall()
        muted=self.run_job(writer,'mute',jobs.Author('a','person',True))
        self.assertEqual(muted.state.queue.count_values()[0]['a'],(2,1,1,1))
        self.assertEqual(self.connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items').fetchall(),before)
        unmuted=self.run_job(writer,'unmute',jobs.Author('a','person',False))
        self.assertEqual(unmuted.state.queue.count_values()[0]['a'],(2,2,2,0))
        self.assertEqual(dict(unmuted.state.mutes)['a'],())

    def test_author_commit_failure_keeps_ui_and_committed_policy_unchanged(self):
        class RejectCommit(sqlite3.Connection):
            def commit(inner):raise sqlite3.OperationalError('PRIVATE_COMMIT_ERROR')
        writer=self.writer(RejectCommit)
        self.assertTrue(self.owner.submit(writer,'mute',jobs.Author('a','person',True),self.view))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIsNone(result.value)
        self.assertEqual(author_mutes.read(self.connection,self.sources[0]),())
        self.assertEqual(self.sources,self.original_sources)

    def test_hides_capture_previous_flags_on_the_writer_and_undo_does_not_recreate_rows(self):
        first=dashboard.cached_items(self.connection,'a')[0]
        second=dashboard.cached_items(self.connection,'a')[1]
        group={'_group_items':[first,second]}
        command=flag_writes.freeze('a',group,'hidden',True,dashboard.item_id)
        writer=self.writer()
        self.run_job(writer,'first',self.freeze('a','hidden'))
        hidden=self.run_job(writer,'group',command)
        self.assertEqual(hidden.value.effect.targets,(('a',second['_item_id']),))
        # A vanished target is skipped by Undo, never inserted or replaced.
        # Even fixture pruning uses this same writer and epoch, not a rogue
        # outside connection that would violate the handoff's ownership rule.
        def prune(connection):
            connection.execute('DELETE FROM items WHERE source_id=? AND item_id=?',('a',second['_item_id'])).close()
        self.assertTrue(writer.submit('owned-prune',self.owner._session.operation(prune,content_changed=True)))
        self.assertEqual(self.results(writer)[0].outcome,'committed')
        restored=self.run_job(writer,'undo',jobs.Undo(hidden.value.effect.targets))
        self.assertEqual((restored.value.effect.count,restored.value.effect.targets),(0,()))
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE source_id='a'").fetchone()[0],1)
        self.assertEqual(restored.state.queue.count_values()[0].get('a',(0,0,0,0)),(0,0,0,0))

    def test_late_hide_commit_failure_has_no_undo_receipt_and_preserves_frozen_command(self):
        class RejectCommit(sqlite3.Connection):
            def commit(inner):raise sqlite3.OperationalError('owned commit failed')
        writer=self.writer(RejectCommit)
        command=self.freeze('a','hidden')
        before=pickle.dumps(command)
        self.owner.submit(writer,'hide',command,self.view)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIsNone(result.value)
        self.assertEqual(pickle.dumps(command),before)
        self.assertEqual(self.connection.execute('SELECT hidden FROM items').fetchall(),[(0,)]*5)

    def test_postcommit_collection_failure_does_not_relabel_a_committed_save(self):
        def failed_state(*args):raise ValueError('PRIVATE_BODY_CONTEXT')
        owner=jobs.Jobs(self.catalog,replace(self.helpers,load_state=failed_state))
        writer=self.writer(owner=owner)
        owner.submit(writer,'save',self.freeze('a','saved'),self.view)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertTrue(result.value.applied.value)
        self.assertIsNone(result.state)
        self.assertTrue(result.state_error)
        self.assertNotIn('PRIVATE_',repr(result))
        self.assertEqual(self.connection.execute("SELECT SUM(saved) FROM items WHERE source_id='a'").fetchone()[0],1)

    def test_counts_health_and_preferences_collect_under_one_read_only_epoch(self):
        seen=[]
        def observed(connection,source):
            seen.append((connection.in_transaction,connection.execute('PRAGMA query_only').fetchone()[0]))
            dashboard.load_source_state(connection,source)
        owner=jobs.Jobs(self.catalog,replace(self.helpers,load_state=observed))
        writer=self.writer(owner=owner)
        result=self.run_job(writer,'observe',None,owner=owner)
        self.assertEqual(seen,[(True,1)]*4)
        self.assertEqual(result.state.queue.mark,result.value.applied.mark)
        with self.assertRaises(FrozenInstanceError):result.state.sources=()
        self.assertLess(len(pickle.dumps(result.state)),10000)
        with closing(BodyStore(self.connection)) as bodies, closing(dashboard.make_queue_store(self.connection,self.sources,bodies)) as store:
            store.cutoff=0
            self.connection.execute('PRAGMA query_only=ON').close()
            with queue_handoff.ReaderFrames(store).frame(result.state.queue,result.state.queue.scope) as ready:
                self.assertTrue(ready)
                self.assertEqual(store.counts(),store._count_values())
                self.assertEqual(item_body(store.rows(source_id='b')[0],strict=True),'OWN_OLD_NOTE')

    def test_catalog_omits_credentials_paths_and_later_ui_edits(self):
        serialized=pickle.dumps(self.catalog)
        self.sources[0]['url']='https://reddit.com/r/changed/.rss'
        self.sources[0]['exclude_authors']='["changed"]'
        self.sources[2]['query']='CHANGED_PRIVATE_QUERY'
        self.assertEqual(pickle.dumps(self.catalog),serialized)
        for private in (b'PRIVATE_QUERY',b'PRIVATE_PATH',b'PRIVATE_MEDIA',b'changed'):
            self.assertNotIn(private,serialized)
        with self.assertRaises(FrozenInstanceError):self.catalog.sources=()

    def test_refresh_freeze_rejects_live_records_stores_and_mutable_nested_values(self):
        prepared=dashboard.prepare_cache_items('a',[post('Complete','A'*2097152+'OWN_END')])
        command=jobs.Refresh('a',prepared)
        self.assertIs(command.items,prepared)
        self.assertIs(command.items.rows[0].data,prepared.rows[0].data)
        for bad in ([post('Live')],replace(prepared,rows=list(prepared.rows)),
                    replace(prepared,rows=(PreparedRow('id','{}','{}',[]),)),
                    replace(prepared,newest_published={'body':'LIVE'})):
            with self.subTest(shape=type(bad).__name__),self.assertRaises(ValueError):jobs.Refresh('a',bad)
        with closing(BodyStore(self.connection)) as bodies:
            reference=BodyReference(bodies,'a','id','digest','url')
            with self.assertRaises(ValueError):jobs.Refresh('a',replace(prepared,rows=(PreparedRow('id','{}','{}',(reference,)),)))

    def test_admission_has_no_sql_or_article_decode_and_releases_consumed_payload(self):
        writer=self.writer()
        prepared=dashboard.prepare_cache_items('a',[post('One','OWN_LARGE_END'+'A'*1000000)])
        reference=weakref.ref(prepared)
        command=jobs.Refresh('a',prepared)
        self.connection.set_authorizer(lambda *_:sqlite3.SQLITE_DENY)
        try:
            with mock.patch.object(type(prepared),'__getitem__',side_effect=AssertionError('source decoded during admission')):
                self.assertTrue(self.owner.submit(writer,'large',command,self.view))
                result=self.results(writer)[0]
        finally:self.connection.set_authorizer(None)
        self.assertEqual(result.outcome,'committed')
        self.assertFalse(result.state_error)
        del command,prepared,result
        gc.collect()
        self.assertIsNone(reference(),'idle job owner retained the consumed source payload')

    def test_invalid_identity_or_preference_is_rejected_before_admission(self):
        with self.assertRaises(ValueError):self.owner.operation(jobs.Author('mail','person',True))
        with self.assertRaises(ValueError):self.owner.operation(jobs.Failure('unknown','Owned error'))
        with self.assertRaises(ValueError):jobs.Undo([('a','b')])
        with self.assertRaises(ValueError):jobs.Author('a','not an author',True)
        with self.assertRaises(ValueError):jobs.Failure('a','A'*1025)

    def test_automatic_outer_rollback_cannot_commit_an_error_record_on_its_own(self):
        self.connection.execute('''CREATE TRIGGER reject_outer BEFORE INSERT ON items
            WHEN NEW.data LIKE '%OWN_ABORT%' BEGIN SELECT RAISE(ROLLBACK,'PRIVATE_TRIGGER_PAYLOAD'); END''').close()
        writer=self.writer()
        before=self.rows()
        health=self.connection.execute('SELECT * FROM source_state').fetchall()
        self.owner.submit(writer,'abort',self.command('a',[post('First','OWN_ABORT')]),self.view)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'unknown')
        self.assertIsNone(result.value)
        self.assertIsNone(result.state)
        self.assertNotIn('PRIVATE_',repr(result))
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(),health)
        self.assertFalse(writer.submit('retry',lambda _:True))

    def test_metadata_cannot_write_after_commit_and_leaves_other_rows_unchanged(self):
        def attempted_write(connection,source):
            connection.execute('UPDATE items SET saved=1').close()
        owner=jobs.Jobs(self.catalog,replace(self.helpers,load_state=attempted_write))
        writer=self.writer(owner=owner)
        owner.submit(writer,'save',self.freeze('a','saved'),self.view)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertTrue(result.state_error)
        self.assertIsNone(result.state)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],1)

    def test_delayed_author_state_cannot_install_old_counts_or_preferences(self):
        writer=self.writer()
        initial=self.run_job(writer,'initial',None)
        muted=self.run_job(writer,'mute',jobs.Author('a','person',True))
        with closing(BodyStore(self.connection)) as bodies, closing(dashboard.make_queue_store(self.connection,self.sources,bodies)) as store:
            store.cutoff=0
            self.connection.execute('PRAGMA query_only=ON').close()
            frames=queue_handoff.ReaderFrames(store)
            with frames.frame(initial.state.queue,initial.state.queue.scope) as ready:
                self.assertFalse(ready)
                self.assertIsNone(store._counts)
                self.assertEqual(self.sources,self.original_sources)
            with frames.frame(muted.state.queue,muted.state.queue.scope) as ready:
                self.assertTrue(ready)
                self.assertEqual(store.counts()[0]['a'],(2,1,1,1))
                self.assertEqual(store.counts(),store._count_values())
                self.assertEqual(dict(muted.state.mutes)['a'],('person',))

    def test_empty_snapshot_is_not_an_unchanged_certificate(self):
        writer=self.writer()
        empty=self.run_job(writer,'empty-mail',self.command('mail',[]))
        self.assertTrue(empty.value.applied.value)
        self.assertEqual(empty.value.effect.count,0)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE source_id='mail'").fetchone()[0],0)
        self.assertEqual(self.health(empty.state,'mail')['_cache_available'],'1')
        self.assertEqual(self.health(empty.state,'mail')['_item_count'],'0')

    def test_unknown_commit_requires_new_epoch_recovery_and_preserves_actual_saved_data(self):
        class UnknownCommit(sqlite3.Connection):
            calls=0
            def commit(inner):
                super().commit()
                inner.calls+=1
                if inner.calls==2:raise sqlite3.OperationalError('owned error after commit')
        writer=self.writer(UnknownCommit)
        initial=self.run_job(writer,'initial',None)
        self.owner.submit(writer,'save',self.freeze('a','saved'),self.view)
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'unknown')
        self.assertIsNone(result.value)
        self.assertIsNone(result.state)
        self.assertTrue(writer.close(2))
        recovered_owner=jobs.Jobs(self.catalog,self.helpers)
        recovered_writer=self.writer(owner=recovered_owner)
        recovered=self.run_job(recovered_writer,'recovered',None,owner=recovered_owner)
        self.assertNotEqual(initial.state.queue.mark.session,recovered.state.queue.mark.session)
        self.assertEqual(recovered.state.queue.count_values()[1]['saved'],(1,1))
        with closing(BodyStore(self.connection)) as bodies, closing(dashboard.make_queue_store(self.connection,self.sources,bodies)) as store:
            store.cutoff=0
            self.connection.execute('PRAGMA query_only=ON').close()
            frames=queue_handoff.ReaderFrames(store)
            with frames.frame(initial.state.queue,initial.state.queue.scope) as ready:self.assertFalse(ready)
            with frames.frame(recovered.state.queue,recovered.state.queue.scope) as ready:
                self.assertTrue(ready)
                self.assertEqual(store.rows(source_id='a')[0]['_saved'],'1')

    def test_state_packet_rejects_mutable_unknown_or_oversized_sidecars(self):
        writer=self.writer()
        state=self.run_job(writer,'initial',None).state
        for fields in ([('a',())],(('unknown',()),),
                       (('a',(('_body','PRIVATE_ARTICLE'),)),)):
            with self.subTest(shape=type(fields).__name__),self.assertRaises(ValueError):replace(state,sources=fields)
        oversized=tuple((source_id,tuple((key,'A'*300000 if key=='_etag' else value) for key,value in values))
                        for source_id,values in state.sources)
        with self.assertRaisesRegex(ValueError,'packet budget'):replace(state,sources=oversized)
        with self.assertRaises(ValueError):replace(state,mutes=(('unknown',('person',)),))
        with self.assertRaises(ValueError):replace(state,mutes=(('a',['person']),))


if __name__=='__main__':unittest.main()
