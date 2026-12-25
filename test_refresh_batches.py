"""One refresh publication, bounded retained results, usable cached views."""
from contextlib import ExitStack
from dataclasses import replace
import curses
import gc
import sqlite3
import threading
import time
import unittest
from unittest import mock
import weakref

import cache_jobs
import dashboard
import flag_writes
import refresh_batches
import test_cache_jobs as job_fixtures
from test_filter_modes import ViewFixture, post
from test_refresh_budget import LimitedWorker, source
from test_dashboard import GridWindow


def command(identity, title=None, body=None):
    items=dashboard.prepare_cache_items(identity,[post(title or identity,body)])
    return cache_jobs.Refresh.freeze(identity,dashboard.SourceRefresh(items))


class CycleTests(unittest.TestCase):
    def test_all_due_sources_join_before_bounded_admission_and_finish_out_of_order(self):
        cycle=refresh_batches.Cycle()
        sources=[{**source(identity),'url':f'https://{identity}.invalid/feed'} for identity in 'abcde']
        sources.append({**source('paused'),'paused':'True'})
        schedule=dashboard.RefreshSchedule(sources,now=0,batch=cycle)
        worker=LimitedWorker(2)
        self.assertEqual(schedule.submit_due(worker,now=0),2)
        self.assertEqual(tuple(cycle.members),tuple('abcde'))
        for identity in 'badce':
            self.assertIn(('refresh',identity),worker.pending)
            worker.consume(identity)
            schedule.writing.add(identity)
            cycle.add(cache_jobs.Failure(identity,'Owned timeout') if identity=='d' else command(identity))
            self.assertEqual(cycle.ready,identity=='e')
            schedule.submit_due(worker,now=1)
            self.assertLessEqual(len(worker.pending),2)
        packet=cycle.packet()
        self.assertEqual(tuple(part.source_id for part in packet.commands),tuple('abcde'))
        self.assertIsInstance(packet.commands[3],cache_jobs.Failure)
        cycle.submitted()
        self.assertFalse(cycle.ready)
        self.assertFalse(cycle.results)
        self.assertEqual(cycle.retained_bytes,0)
        self.assertEqual(schedule.submit_due(worker,now=10000),0)
        self.assertEqual(len(worker.calls),5)

    def test_repeated_manual_requests_coalesce_into_one_followup_after_batch_commit(self):
        cycle=refresh_batches.Cycle()
        schedule=dashboard.RefreshSchedule([source('a')],now=0,batch=cycle)
        worker=LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        for _ in range(20):self.assertFalse(schedule.request(worker,'a',force=True))
        worker.consume('a')
        schedule.writing.add('a')
        cycle.add(command('a'))
        self.assertEqual(schedule.submit_due(worker,now=1),0)
        self.assertTrue(cycle.ready)
        cycle.submitted()
        for _ in range(20):self.assertFalse(schedule.request(worker,'a',force=True))
        self.assertEqual(list(schedule.manual),['a'])
        schedule.finished('a','',now=2)
        cycle.clear()
        self.assertEqual(schedule.submit_due(worker,now=2),1)
        self.assertEqual(len(worker.calls),2)
        self.assertTrue(worker.calls[-1][4])
        self.assertEqual(tuple(cycle.members),('a',))

    def test_manual_group_joins_active_batch_even_when_network_slots_are_full(self):
        cycle=refresh_batches.Cycle()
        schedule=dashboard.RefreshSchedule([source(identity) for identity in 'abc'],now=0,batch=cycle)
        schedule.next_due.update(b=999,c=999)
        worker=LimitedWorker(1)
        schedule.submit_due(worker,now=0)
        for identity in 'bc':self.assertFalse(schedule.request(worker,identity,force=True))
        self.assertEqual(tuple(cycle.members),tuple('abc'))
        self.assertEqual(list(schedule.manual),['b','c'])

    def test_memory_overflow_keeps_cached_source_and_drops_its_prepared_payload(self):
        first=command('a')
        cycle=refresh_batches.Cycle(max_bytes=first.retained_bytes)
        cycle.join('ab')
        cycle.add(first)
        large=command('b',body='OWN_LARGE_END'+'A'*1000000)
        reference=weakref.ref(large.items)
        cycle.add(large)
        del large
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(cycle.retained_bytes,first.retained_bytes)
        self.assertIsInstance(cycle.results['b'],cache_jobs.Failure)
        self.assertIn('cached items retained',cycle.results['b'].message)
        self.assertTrue(cycle.ready)
        cycle.clear()
        self.assertFalse(cycle.members or cycle.results)

    def test_large_public_cohort_stages_every_result_under_the_memory_limit(self):
        stage, cycle = refresh_batches.Staging(), refresh_batches.Cycle()
        self.addCleanup(cycle.clear)
        identities = tuple(str(index) for index in range(40))
        cycle.join(identities)
        for identity in identities:
            cycle.add(stage.store(command(identity, body=identity + 'x'*600000)))
        self.assertTrue(cycle.ready)
        self.assertEqual(cycle.retained_bytes, 0)
        self.assertGreater(stage.retained_bytes, cache_jobs.MAX_REFRESH_BATCH_BYTES)
        for part in cycle.packet().commands:
            self.assertEqual(part.load().source_id, part.source_id)
        cycle.clear()
        self.assertEqual(stage.retained_bytes, 0)

    def test_deadline_does_not_slip_as_more_sources_join(self):
        tick = [0]
        cycle = refresh_batches.Cycle(clock=lambda: tick[0], deadline=4)
        cycle.join('ab')
        cycle.add(command('a'))
        tick[0] = 3
        cycle.join('c')
        self.assertFalse(cycle.expired())
        tick[0] = 4
        self.assertTrue(cycle.expired())
        self.assertEqual(cycle.missing(), ('b', 'c'))

    def test_packet_rejects_partial_duplicate_unknown_and_mutable_results(self):
        cycle=refresh_batches.Cycle()
        cycle.join('ab')
        with self.assertRaises(ValueError):cycle.packet()
        with self.assertRaises(ValueError):cycle.add(command('c'))
        cycle.add(command('a'))
        with self.assertRaises(ValueError):cycle.add(command('a'))
        with self.assertRaises(ValueError):cache_jobs.RefreshBatch([command('a')])
        with self.assertRaises(ValueError):cache_jobs.RefreshBatch((command('a'),command('a')))

    def test_admission_never_decodes_or_reaccounts_body_rows(self):
        part=command('a',body='A'*1000000+'OWN_END')
        cycle=refresh_batches.Cycle()
        cycle.join(('a',))
        with mock.patch.object(type(part.items),'__getitem__',side_effect=AssertionError('body decode')):
            cycle.add(part)
            self.assertIs(cycle.packet().commands[0],part)


class BatchJobTests(unittest.TestCase):
    setUp=job_fixtures.CacheJobTests.setUp
    writer=job_fixtures.CacheJobTests.writer
    results=job_fixtures.CacheJobTests.results
    run_job=job_fixtures.CacheJobTests.run_job
    command=job_fixtures.CacheJobTests.command
    freeze=job_fixtures.CacheJobTests.freeze
    rows=job_fixtures.CacheJobTests.rows
    health=job_fixtures.CacheJobTests.health

    def test_three_results_make_one_committed_snapshot_and_preserve_flags(self):
        writer=self.writer()
        self.run_job(writer,'save',self.freeze('a','saved'))
        self.run_job(writer,'read',self.freeze('a','read'))
        commands=(self.command('a',[post('First','OWN_NEW_A_END')]),
                  self.command('b',[post('Other','OWN_NEW_B_END')]),
                  cache_jobs.Failure('mail','Owned timeout'))
        with mock.patch.object(self.owner,'collect',wraps=self.owner.collect) as collect:
            result=self.run_job(writer,'batch',cache_jobs.RefreshBatch(commands))
        self.assertEqual(collect.call_count,1)
        effects=result.value.effect.refreshes
        self.assertEqual([effect.kind for effect in effects],['refresh','refresh','failure'])
        self.assertEqual([effect.changed for effect in effects],[True,True,False])
        self.assertEqual(self.health(result.state,'mail')['_error'],'Owned timeout')
        first=next(row for row in dashboard.cached_items(self.connection,'a') if row['title']=='First')
        self.assertEqual((first['_saved'],first['_read']),('1','1'))
        self.assertEqual(dashboard.item_body(first),'OWN_NEW_A_END')
        self.assertEqual(dashboard.item_body(dashboard.cached_items(self.connection,'b')[0]),'OWN_NEW_B_END')
        self.assertEqual(self.sources,self.original_sources)
        self.assertNotIn('PRIVATE_',repr(result))

    def test_one_source_savepoint_failure_keeps_other_success_and_sanitizes_error(self):
        def commit(connection,source,update):
            result=dashboard.commit_source_refresh(connection,source,update)
            if source['id']=='b':raise ValueError('PRIVATE_BODY_DO_NOT_DISPLAY')
            return result
        owner=cache_jobs.Jobs(self.catalog,replace(self.helpers,commit_refresh=commit))
        writer=self.writer(owner=owner)
        old_b=dashboard.cached_items(self.connection,'b')[0]['body']
        result=self.run_job(writer,'batch',cache_jobs.RefreshBatch((
            self.command('a',[post('First','OWN_NEW_A_END')]),
            self.command('b',[post('Other','OWN_UNCOMMITTED_END')]))),owner=owner)
        self.assertTrue(result.value.effect.refreshes[0].changed)
        self.assertTrue(result.value.effect.refreshes[1].error)
        self.assertEqual(dashboard.cached_items(self.connection,'b')[0]['body'],old_b)
        self.assertNotIn('PRIVATE_',repr(result))
        self.assertIn('1 failed',refresh_batches.summary(result.value.effect.refreshes))

    def test_disk_error_record_failure_rolls_back_entire_batch_without_false_ack(self):
        def record_error(*args):raise sqlite3.OperationalError('PRIVATE_DISK_DETAILS')
        owner=cache_jobs.Jobs(self.catalog,replace(self.helpers,record_error=record_error))
        writer=self.writer(owner=owner)
        before=self.rows()
        packet=cache_jobs.RefreshBatch((self.command('a',[post('First','OWN_BAD_END')]),
                                       cache_jobs.Failure('b','Owned timeout')))
        self.assertTrue(owner.submit(writer,'batch',packet,self.view))
        result=self.results(writer)[0]
        self.assertEqual(result.outcome,'failed')
        self.assertIsNone(result.value)
        self.assertEqual(self.rows(),before)
        self.assertNotIn('PRIVATE_',repr(result))

    def test_304_empty_and_failed_sources_share_one_receipt(self):
        writer=self.writer()
        result=self.run_job(writer,'mixed',cache_jobs.RefreshBatch((
            self.command('a',None,etag='owned-304'),self.command('local',[]),
            cache_jobs.Failure('mail','Owned unavailable'))))
        effects=result.value.effect.refreshes
        self.assertFalse(effects[0].changed)
        self.assertTrue(effects[1].changed)
        self.assertEqual(dashboard.cached_items(self.connection,'local'),[])
        self.assertEqual(self.health(result.state,'a')['_etag'],'owned-304')
        self.assertTrue(dashboard.cached_items(self.connection,'mail'))


class BatchViewTests(ViewFixture):
    def test_old_view_and_filters_remain_usable_until_one_atomic_batch_commit(self):
        self.hold=True
        before=self.writes.state.queue.mark
        packet=cache_jobs.RefreshBatch((command('a','First','OWN_NEW_A_END'),
                                       command('b','Other-0','OWN_NEW_B_END')))
        self.assertTrue(self.writes.submit(packet,user=False))
        self.assertTrue(self.started.wait(1))
        self.assertEqual(self.ready_view(True),[
            ('First','OWN_First_COMPLETE_END'),('noise','OWN_noise_COMPLETE_END')])
        self.assertEqual(self.writes.state.queue.mark,before)
        self.assertTrue(self.writes.source_pending('a') and self.writes.source_pending('b'))
        self.assertFalse(self.connection.in_transaction)
        self.release.set()
        events=self.drain()
        self.assertEqual(len(events),1)
        self.assertEqual(events[0].effect.kind,'refresh-batch')
        self.assertGreater(self.writes.state.queue.mark.content_revision,before.content_revision)
        self.ready_view(True)
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready)
            rows=self.store.rows(source_id='a')
            self.assertEqual(dashboard.item_body(rows[0]),'OWN_NEW_A_END')
            self.assertEqual(dashboard.item_body(self.store.rows(source_id='b')[0]),'OWN_NEW_B_END')
            for mode in (False,True):
                self.store.set_include_filtered(mode)
                self.assertEqual(self.store.counts(),self.store._count_values())

    def test_pending_save_is_confirmed_after_batch_commit_not_during_collection(self):
        with self.writes.frame():
            item=self.store.rows(source_id='a')[0]
            save=flag_writes.freeze('a',item,'saved',True,dashboard.item_id)
        self.hold=True
        packet=cache_jobs.RefreshBatch((command('a','First','OWN_NEW_A_END'),command('b','Other-0')))
        self.assertTrue(self.writes.submit(packet,user=False))
        self.assertTrue(self.started.wait(1))
        self.assertTrue(self.writes.submit(save))
        self.assertTrue(self.writes.user_pending)
        self.assertEqual(self.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],0)
        self.release.set()
        events=self.drain()
        self.assertEqual([event.effect.kind for event in events],['refresh-batch','flag'])
        self.assertTrue(events[-1].accepted)
        self.ready_view(True)
        with self.writes.frame():self.assertEqual(self.store.rows(source_id='a')[0]['_saved'],'1')


class BatchControllerTests(ViewFixture):
    def exercise(self,width,*,expire_last=False):
        self.sources[0]['_items']=self.store.rows(source_id='a',raw=True)
        self.sources[0]['_display_items']=self.store.rows(source_id='a')
        self.sources[1]['_items']=self.store.rows(source_id='b',raw=True)
        self.sources[1]['_display_items']=self.store.rows(source_id='b')
        dashboard.add_combined_views(self.sources,self.store)
        # Browse a physical source first; this is not an Unread read-on-leave test.
        physical=next(source for source in self.sources if source['id']=='a')
        self.sources[:]=[physical,*(source for source in self.sources if source is not physical)]
        gates={identity:threading.Event() for identity in 'ab'}
        self.addCleanup(lambda:[gate.set() for gate in gates.values()])
        cycles,frames,workers=[],[],[]
        real_cycle,real_worker=refresh_batches.Cycle,dashboard.BackgroundWorker
        real_draw=dashboard.draw
        phase=[0]
        ready=[False]
        still=[0,0]
        clock=[0]
        deadline=time.monotonic()+5
        case=self

        class Cycle(real_cycle):
            def __init__(self,*args,**kwargs):
                if expire_last:
                    kwargs.update(clock=lambda: clock[0], deadline=4)
                super().__init__(*args,**kwargs)
                cycles.append(self)

        def fetch(source,*_):
            identity=source['id']
            if not gates[identity].wait(4):raise AssertionError('owned source gate not released')
            return command(identity,'First' if identity=='a' else 'Other-0',f'OWN_NEW_{identity.upper()}_END')

        class Window(GridWindow):
            def timeout(window,value):pass
            def keypad(window,value):pass
            def clearok(window,value):pass
            def refresh(window):case.assertFalse(case.connection.in_transaction)
            def getch(window):
                case.assertFalse(case.connection.in_transaction)
                if time.monotonic()>deadline:raise AssertionError(f'batch controller did not finish phase {phase[0]}')
                cycle=cycles[0]
                if phase[0]==0 and ready[0]:
                    gates['a'].set()
                    phase[0]=1
                elif phase[0]==1 and 'a' in cycle.results:
                    still[:]=[len(frames),0]
                    phase[0]=2
                elif phase[0]==2:
                    case.assertEqual(len(frames),still[0],'idle source completion repainted the UI')
                    still[1]+=1
                    if still[1]>=20:
                        phase[0]=3
                        return curses.KEY_RIGHT
                elif phase[0]==3 and frames[-1][0]=='items':
                    phase[0]=4
                    return ord('s')
                elif phase[0]==4 and not case.writes.user_pending and case.connection.execute(
                        "SELECT saved FROM items WHERE source_id='a' AND position=0").fetchone()[0]==1:
                    case.assertIn('OWN_First_COMPLETE_END',frames[-1][1])
                    case.assertFalse(gates['b'].is_set())
                    case.assertTrue(cycle.results)
                    if expire_last:
                        clock[0]=4
                    else:
                        gates['b'].set()
                    phase[0]=5
                elif phase[0]==5 and not cycle.members and ready[0] and 'OWN_NEW_A_END' in frames[-1][1]:
                    case.assertEqual(frames[-1][2],'First','refresh changed the selected item')
                    phase[0]=6
                    if expire_last:
                        case.assertIn('deadline reached',case.connection.execute(
                            "SELECT error FROM source_state WHERE source_id='b'").fetchone()[0])
                        gates['b'].set()
                    else:
                        return ord('q')
                elif phase[0]==6 and expire_last and ('refresh','b') not in workers[0].pending:
                    before=case.connection.execute("SELECT data FROM items WHERE source_id='b'").fetchall()
                    case.assertNotIn('OWN_NEW_B_END',str(before))
                    return ord('q')
                time.sleep(.001)
                return -1

        def draw(*args,**kwargs):
            result=real_draw(*args,**kwargs)
            ready[0]=args[13].readable and 0<=args[4]<len(args[3])
            if ready[0]:
                text='\n'.join(line for line,_ in args[13].lines)
                if phase[0]<5:self.assertNotIn('OWN_NEW_',text)
                frames.append((args[7],text,args[3][args[4]]['title']))
            return result

        def worker(*args,**kwargs):
            owner=real_worker(*args,**kwargs)
            workers.append(owner)
            return owner

        with ExitStack() as stack:
            for name,value in (('refresh_write_source',fetch),('draw',draw),('BackgroundWorker',worker),
                               ('set_terminal_mouse',lambda *_:None),('clear_terminal_graphics',lambda:None),
                               ('InlineImage',mock.Mock()),
                               ('fetch_url',mock.Mock(side_effect=AssertionError('network forbidden')))):
                stack.enter_context(mock.patch.object(dashboard,name,value))
            stack.enter_context(mock.patch.object(refresh_batches,'Cycle',Cycle))
            stack.enter_context(mock.patch.object(refresh_batches,'STAGE_THRESHOLD',1))
            collect=stack.enter_context(mock.patch.object(self.writes.jobs,'collect',wraps=self.writes.jobs.collect))
            for name in ('ACS_HLINE','ACS_VLINE'):
                stack.enter_context(mock.patch.object(curses,name,0,create=True))
            window=Window(width,24)
            try:
                dashboard._run_ui(window,self.sources,self.connection,'Owned batch fixture',self.bodies,self.store,writes=self.writes)
            finally:
                for gate in gates.values():gate.set()
                self.assertTrue(self.writes.close(2))
                for owner in workers:
                    owner.close()
                    for thread in owner.threads:thread.join(1)
        self.assertEqual(phase[0],6)
        self.assertEqual(sum(call.args[1].effect.kind=='refresh-batch' for call in collect.call_args_list),1)
        self.assertTrue(all(owner.closed and not any(thread.is_alive() for thread in owner.threads) for owner in workers))
        self.assertFalse(cycles[0].results or cycles[0].members)
        self.rendered=window

    def test_partial_source_completion_does_not_repaint_and_save_navigation_work_at_96_columns(self):
        self.exercise(96)

    def test_partial_source_completion_does_not_repaint_and_save_navigation_work_at_180_columns(self):
        self.exercise(180)

    def test_deadline_publishes_available_content_once_and_ignores_a_late_result(self):
        self.exercise(180, expire_last=True)


if __name__=='__main__':unittest.main()
