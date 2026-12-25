"""Owned cache handoff contracts, not native terminal or live UI integration."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
from pathlib import Path
import pickle
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from cache_writer import SerialWrites
import dashboard
import flag_writes
from item_store import BodyStore, item_body
import queue_handoff as handoff
import queue_store


CUTOFF=1791590400


def post(title,offset=None,**fields):
    item={'title':title,'url':'https://fixture.invalid/'+title,'body':title+'_OWN_END',**fields}
    if offset is not None:
        item['published']=datetime.fromtimestamp(CUTOFF+offset,timezone.utc).isoformat()
    return item


class QueueHandoffTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-handoff-')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'owned.sqlite3'
        self.connection=dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources=[
            {'id':'__today__','type':'combined','view':'today'},
            {'id':'__finance-updates__','type':'combined','view':'finance-updates'},
            {'id':'a','title':'A','type':'rss','group':'AI labs & APIs','exclude_title_terms':'["meme"]'},
            {'id':'b','title':'B','type':'rss','group':'Business & finance'},
        ]
        dashboard.cache_items(self.connection,'a',[post('Boundary',1),post('Recent',500),post('Meme',1)],30)
        dashboard.cache_items(self.connection,'b',[post('Other')],30)
        self.session=handoff.Session.start(self.connection)
        self.bodies=BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.store=dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(self.store.close)
        self.store.cutoff=CUTOFF
        self.scope=handoff.Scope.from_store(self.store)
        self.collector=handoff.Collector()
        self.frames=handoff.ReaderFrames(self.store)
        self.connection.execute('PRAGMA query_only=ON').close()

    def capture(self,scope=None):
        return self.collector.capture(self.connection,self.session.observe(self.connection),scope or self.scope)

    def writer(self,kind=sqlite3.Connection):
        def factory():
            connection=sqlite3.connect(self.path,timeout=.02,factory=kind)
            connection.execute('PRAGMA synchronous=FULL').close()
            return connection
        writer=SerialWrites(factory)
        self.addCleanup(lambda:self.assertTrue(writer.close(2),'owned writer did not close'))
        self.assertTrue(writer.ready.wait(2))
        self.assertFalse(writer.error)
        return writer

    def result(self,writer):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            if results:=writer.poll():return results[0]
            threading.Event().wait(.001)
        self.fail('owned writer did not return its receipt')

    def write(self,writer,key,operation,scope=None,**changes):
        collector=handoff.Collector()
        scope=scope or self.scope
        self.assertTrue(writer.submit(key,self.session.operation(operation,**changes),
            collect=lambda connection,value:collector.capture(connection,value,scope)))
        result=self.result(writer)
        self.assertEqual(result.outcome,'committed',result)
        self.assertFalse(result.state_error)
        return result.state

    def test_new_clock_snapshot_replaces_today_counts_and_pages_not_source_pages(self):
        initial=self.capture()
        today,source=self.store.rows(view='today'),self.store.rows(source_id='a')
        with self.frames.frame(initial,self.scope) as ready:
            self.assertTrue(ready)
            self.assertEqual(len(today),2)
            before=source[0]
            token=today.token
        later=replace(self.scope,cutoff=CUTOFF+2)
        current=self.capture(later)
        self.assertEqual(current.count_values()[1]['today'],(1,1))
        with self.frames.frame(current,later) as ready:
            self.assertTrue(ready)
            self.assertEqual(len(today),1)
            self.assertNotEqual(today.token,token)
            self.assertIs(source[0],before)
        self.assertFalse(self.connection.in_transaction)

    def test_old_epoch_is_rejected_without_publishing_or_reading_new_content(self):
        initial=self.capture()
        with self.frames.frame(initial,self.scope):
            before=self.store.rows(source_id='a')[0]
            counts=self.store.counts()
            generation=self.store.generation
        writer=self.writer()
        command=flag_writes.freeze('a',before,'hidden',True,dashboard.item_id)
        current=self.write(writer,'hide',lambda connection:flag_writes.apply(connection,command))
        with self.frames.frame(initial,self.scope) as ready:
            self.assertFalse(ready)
            self.assertIs(self.store._counts,counts)
            self.assertEqual(self.store.generation,generation)
        with self.frames.frame(current,self.scope) as ready:
            self.assertTrue(ready)
            self.assertEqual(self.store.counts()[0]['a'],(2,1,1,1))
            self.assertEqual(self.store.counts(),self.store._count_values())

    def test_frame_pins_rows_and_bodies_across_a_later_wal_commit(self):
        mode=self.connection.execute('PRAGMA journal_mode').fetchone()[0]
        self.assertIn(mode,('wal','delete'))
        initial=self.capture()
        writer=self.writer()
        def update(connection):
            dashboard.cache_items(connection,'a',[post('Boundary',1,body='OWN_NEW_BODY'),post('New',600)],30)
            return True
        with self.frames.frame(initial,self.scope) as ready:
            self.assertTrue(ready)
            if mode=='wal':
                current=self.write(writer,'refresh',update,content_changed=True)
            else:
                # Older SQLite retains the real rollback-journal guard. A
                # pinned reader prevents commit instead of exposing new data.
                writer.submit('busy',self.session.operation(update,content_changed=True))
                result=self.result(writer)
                self.assertEqual(result.outcome,'failed')
                self.assertIsNone(result.state)
                current=None
            rows=self.store.rows(source_id='a')
            self.assertEqual(rows[0]['title'],'Boundary')
            self.assertEqual(item_body(rows[0],strict=True),'Boundary_OWN_END')
            self.assertEqual(len(rows),2)
            self.assertEqual(self.store.counts(),initial.count_values())
        if current is None:current=self.write(writer,'refresh',update,content_changed=True)
        with self.frames.frame(current,self.scope) as ready:
            self.assertTrue(ready)
            self.assertEqual(item_body(self.store.rows(source_id='a')[0],strict=True),'OWN_NEW_BODY')
            self.assertEqual(self.store.counts(),self.store._count_values())

    def test_clock_forecast_reuses_metadata_without_sql_counts_or_body_reads(self):
        first=self.capture()
        with self.frames.frame(first,self.scope):
            row=self.store.rows(source_id='a')[0]
            token=self.store.rows(view='today').token
            counts=self.store.counts()
        later=replace(self.scope,cutoff=CUTOFF+.5)
        with mock.patch.object(queue_store,'count_values',side_effect=AssertionError('unexpected recount')):
            second=self.capture(later)
            with self.frames.frame(second,later) as ready:
                self.assertTrue(ready)
                self.assertIs(self.store.rows(source_id='a')[0],row)
                self.assertIs(self.store.counts(),counts)
                self.assertEqual(self.store.rows(view='today').token,token)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_exact_and_publication_day_boundary_semantics_and_clock_rollback(self):
        initial=self.capture()
        self.assertTrue(initial.valid_for(replace(self.scope,cutoff=CUTOFF+1)))
        self.assertFalse(initial.valid_for(replace(self.scope,cutoff=CUTOFF+1.01)))
        self.assertFalse(initial.valid_for(replace(self.scope,cutoff=CUTOFF-1)))
        day=replace(initial,boundary=handoff.Boundary(CUTOFF+1,False))
        self.assertFalse(day.valid_for(replace(self.scope,cutoff=CUTOFF+1)))
        self.assertTrue(day.valid_for(replace(self.scope,cutoff=CUTOFF+.9)))

    def test_policy_and_filter_changes_require_a_fresh_matching_snapshot(self):
        initial=self.capture()
        include=replace(self.scope,include_filtered=True)
        with self.frames.frame(initial,include) as ready:self.assertFalse(ready)
        current=self.capture(include)
        with self.frames.frame(current,include) as ready:
            self.assertTrue(ready)
            self.assertEqual(len(self.store.rows(source_id='a')),3)
            self.assertEqual(self.store.counts(),self.store._count_values())
        policy=replace(include,settings=(replace(include.settings[0],titles=()),*include.settings[1:]))
        with self.frames.frame(current,policy) as ready:self.assertFalse(ready)

    def test_metadata_capture_never_reads_article_json_and_snapshot_is_immutable(self):
        def authorizer(action,table,column,*_):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in ('data','summary') else sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorizer)
        try:snapshot=self.capture()
        finally:self.connection.set_authorizer(None)
        with self.assertRaises(FrozenInstanceError):snapshot.scope=self.scope
        self.assertLess(len(pickle.dumps(snapshot)),5000)
        counts=snapshot.count_values()
        counts[0].clear()
        self.assertTrue(snapshot.count_values()[0])
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_reader_requires_query_only_idle_connection_and_rolls_back_on_error(self):
        snapshot=self.capture()
        self.connection.execute('PRAGMA query_only=OFF').close()
        with self.assertRaisesRegex(ValueError,'query-only'):
            with self.frames.frame(snapshot,self.scope):pass
        self.connection.execute('PRAGMA query_only=ON').close()
        self.connection.execute('BEGIN').close()
        with self.assertRaisesRegex(ValueError,'existing transaction'):
            with self.frames.frame(snapshot,self.scope):pass
        self.connection.rollback()
        with self.assertRaisesRegex(RuntimeError,'owned draw'):
            with self.frames.frame(snapshot,self.scope):raise RuntimeError('owned draw')
        self.assertFalse(self.connection.in_transaction)

    def test_postcommit_collection_error_is_not_a_failed_write(self):
        writer=self.writer()
        command=flag_writes.freeze('a',post('Boundary',1),'saved',True,dashboard.item_id)
        writer.submit('save',self.session.operation(lambda connection:flag_writes.apply(connection,command)),
                      collect=lambda *_:(_ for _ in ()).throw(ValueError('owned state failure')))
        result=self.result(writer)
        self.assertEqual(result.outcome,'committed')
        self.assertIn('owned state failure',result.state_error)
        self.assertEqual(handoff.read_mark(self.connection).revision,1)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],1)

    def test_failed_transaction_does_not_advance_epoch_or_publish_state(self):
        writer=self.writer()
        initial=self.capture()
        def fail(connection):
            connection.execute('UPDATE items SET saved=1').close()
            raise ValueError('owned late failure')
        writer.submit('fail',self.session.operation(fail))
        result=self.result(writer)
        self.assertEqual(result.outcome,'failed')
        self.assertEqual(handoff.read_mark(self.connection),initial.mark)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],0)

    def test_health_and_false_mutation_keep_warm_pages_and_count_projection(self):
        initial=self.capture()
        with self.frames.frame(initial,self.scope):
            row=self.store.rows(source_id='a')[0]
            generation=self.store.generation
        writer=self.writer()
        collector=handoff.Collector()
        for key,operation in [('observe',self.session.observe),
                ('health',self.session.operation(lambda _:None,items_changed=False)),
                ('stale',self.session.operation(lambda _:False))]:
            with mock.patch.object(queue_store,'count_values',wraps=queue_store.count_values) as count:
                writer.submit(key,operation,collect=lambda connection,value:collector.capture(connection,value,self.scope))
                result=self.result(writer)
                self.assertEqual(result.outcome,'committed')
                self.assertFalse(result.state_error)
                self.assertEqual(count.call_count,int(key=='observe'))
            with self.frames.frame(result.state,self.scope) as ready:
                self.assertTrue(ready)
                self.assertEqual(self.store.generation,generation)
                self.assertIs(self.store.rows(source_id='a')[0],row)

    def test_content_revision_survives_a_later_flag_only_receipt(self):
        initial=self.capture()
        with self.frames.frame(initial,self.scope):
            before=self.store.rows(source_id='a')[0]
            self.assertEqual(item_body(before,strict=True),'Boundary_OWN_END')
            generation=self.store.content_generation
        writer=self.writer()
        def update(connection):
            dashboard.cache_items(connection,'a',[post('Boundary',1,body='OWN_CHANGED_END'),post('Recent',500)],30)
            return True
        changed=self.write(writer,'body',update,content_changed=True)
        command=flag_writes.freeze('a',before,'saved',True,dashboard.item_id)
        latest=self.write(writer,'save',lambda connection:flag_writes.apply(connection,command))
        self.assertEqual(latest.mark.content_revision,changed.mark.content_revision)
        self.assertGreater(latest.mark.items_revision,changed.mark.items_revision)
        with self.frames.frame(latest,self.scope) as ready:
            self.assertTrue(ready)
            row=self.store.rows(source_id='a')[0]
            self.assertEqual(item_body(row,strict=True),'OWN_CHANGED_END')
            self.assertEqual(row['_saved'],'1')
            self.assertGreater(self.store.content_generation,generation)

    def test_duplicate_member_expiry_invalidates_today_even_when_total_is_equal(self):
        writer=self.writer()
        def update(connection):
            connection.execute('DELETE FROM items').close()
            dashboard.cache_items(connection,'a',[post('Older',1,url='https://fixture.invalid/shared')],30)
            dashboard.cache_items(connection,'b',[post('Newer',5,url='https://fixture.invalid/shared')],30)
            connection.execute("UPDATE items SET read=1 WHERE source_id='b'").close()
            return True
        initial=self.write(writer,'duplicates',update,content_changed=True)
        with self.frames.frame(initial,self.scope):
            today=self.store.rows(view='today')
            self.assertEqual((len(today),today.unread_count),(1,1))
            self.assertEqual(today[0]['_dedupe_count'],'2')
            token=today.token
        later=replace(self.scope,cutoff=CUTOFF+2)
        current=self.capture(later)
        with self.frames.frame(current,later) as ready:
            self.assertTrue(ready)
            self.assertEqual((len(today),today.unread_count),(1,0))
            self.assertEqual(today[0]['title'],'Newer')
            self.assertNotEqual(today.token,token)

    def test_publication_day_forecast_is_exclusive_at_actual_day_end(self):
        writer=self.writer()
        day=datetime.fromtimestamp(CUTOFF,timezone.utc).date().isoformat()
        def update(connection):
            connection.execute('DELETE FROM items').close()
            dashboard.cache_items(connection,'a',[post('Day',published=day,_published_precision='day')],30)
            dashboard.cache_items(connection,'b',[],30)
            return True
        initial=self.write(writer,'day',update,content_changed=True)
        self.assertEqual(initial.boundary,handoff.Boundary(CUTOFF+86400,False))
        self.assertFalse(initial.valid_for(replace(self.scope,cutoff=CUTOFF+86400)))
        later=replace(self.scope,cutoff=CUTOFF+86400)
        with self.frames.frame(self.capture(later),later) as ready:
            self.assertTrue(ready)
            self.assertEqual(len(self.store.rows(view='today')),0)

    def test_session_restart_rejects_old_snapshots_and_pending_commands(self):
        initial=self.capture()
        self.connection.execute('PRAGMA query_only=OFF').close()
        replacement=handoff.Session.start(self.connection)
        self.connection.execute('PRAGMA query_only=ON').close()
        self.assertNotEqual(replacement.key,self.session.key)
        with self.frames.frame(initial,self.scope) as ready:self.assertFalse(ready)
        writer=self.writer()
        writer.submit('old',self.session.operation(lambda connection:connection.execute('UPDATE items SET saved=1')))
        result=self.result(writer)
        self.assertEqual(result.outcome,'failed')
        self.assertIn('session changed',result.error)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],0)

    def test_reserved_table_collision_and_active_transaction_are_never_replaced_or_committed(self):
        connection=sqlite3.connect(':memory:')
        self.addCleanup(connection.close)
        connection.execute(f'CREATE TABLE {handoff.TABLE}(owned TEXT)')
        connection.execute(f"INSERT INTO {handoff.TABLE} VALUES('OWN_KEEP')")
        with self.assertRaisesRegex(ValueError,'idle'):handoff.Session.start(connection)
        self.assertTrue(connection.in_transaction)
        connection.commit()
        with self.assertRaisesRegex(ValueError,'unknown definition'):handoff.Session.start(connection)
        self.assertEqual(connection.execute(f'SELECT * FROM {handoff.TABLE}').fetchall(),[('OWN_KEEP',)])

    def test_snapshot_rejects_mutable_oversized_or_noncanonical_count_payloads(self):
        snapshot=self.capture()
        for counts in [({},{}),((('a',[1,1,1,0]),),()),
                       ((('a',(1,1,1,0)),('a',(2,2,2,0))),()),
                       ((('a',(True,1,1,0)),),()),((('a',(1<<63,1,1,0)),),()),
                       ((('x'*300000,(1,1,1,0)),),())]:
            with self.subTest(shape=str(type(counts[0]))):
                with self.assertRaises(ValueError):replace(snapshot,counts=counts)
        for cutoff in (float('nan'),float('inf'),10**1000,True):
            with self.assertRaises(ValueError):replace(self.scope,cutoff=cutoff)
        with self.assertRaises(ValueError):replace(snapshot,boundary=handoff.Boundary(CUTOFF,False))

    def test_rollback_journal_busy_commit_cannot_publish_a_new_epoch(self):
        # Owned compatibility fixture, not a change to the user's journal mode.
        self.connection.execute('PRAGMA query_only=OFF').close()
        self.assertEqual(self.connection.execute('PRAGMA journal_mode=DELETE').fetchone()[0],'delete')
        self.connection.execute('PRAGMA query_only=ON').close()
        initial=self.capture()
        writer=self.writer()
        command=flag_writes.freeze('a',post('Boundary',1),'saved',True,dashboard.item_id)
        with self.frames.frame(initial,self.scope) as ready:
            self.assertTrue(ready)
            writer.submit('busy',self.session.operation(lambda connection:flag_writes.apply(connection,command)))
            result=self.result(writer)
            self.assertEqual(result.outcome,'failed')
            self.assertEqual(handoff.read_mark(self.connection),initial.mark)
            self.assertIsNone(result.state)
        current=self.write(writer,'retry',lambda connection:flag_writes.apply(connection,command))
        with self.frames.frame(current,self.scope) as ready:
            self.assertTrue(ready)
            self.assertEqual(self.store.rows(source_id='a')[0]['_saved'],'1')

    def test_error_after_commit_requires_a_reread_not_a_false_rollback(self):
        class UnknownCommit(sqlite3.Connection):
            def commit(inner):
                super().commit()
                raise sqlite3.OperationalError('owned error after durable commit')
        initial=self.capture()
        writer=self.writer(UnknownCommit)
        command=flag_writes.freeze('a',post('Boundary',1),'saved',True,dashboard.item_id)
        writer.submit('unknown',self.session.operation(lambda connection:flag_writes.apply(connection,command)))
        result=self.result(writer)
        self.assertEqual(result.outcome,'unknown')
        self.assertIsNone(result.state)
        self.assertFalse(writer.submit('unsafe-retry',self.session.observe))
        with self.frames.frame(initial,self.scope) as ready:self.assertFalse(ready)
        recovered=self.capture()
        with self.frames.frame(recovered,self.scope) as ready:
            self.assertTrue(ready)
            self.assertEqual(self.store.rows(source_id='a')[0]['_saved'],'1')
            self.assertEqual(recovered.mark.revision,1)

    def test_collector_cannot_change_thread_owner_after_its_first_snapshot(self):
        self.capture()
        writer=self.writer()
        writer.submit('wrong-owner',self.session.observe,
            collect=lambda connection,value:self.collector.capture(connection,value,self.scope))
        result=self.result(writer)
        self.assertEqual(result.outcome,'committed')
        self.assertIn('thread owner',result.state_error)
        self.assertIsNone(result.state)


if __name__=='__main__':unittest.main()
