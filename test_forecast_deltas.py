"""Save/hide expiry hints against independent full Today/count oracles."""
from dataclasses import replace
import json
import random
import sqlite3
from types import SimpleNamespace
import unittest
from unittest import mock

import cache_jobs
import dashboard
import flag_writes
import queue_handoff as handoff
import queue_store
import test_cache_jobs as fixtures


CUTOFF=dashboard.timestamp_seconds('2026-10-16T00:00:00Z')
post=fixtures.post


class ForecastDeltaTests(unittest.TestCase):
    def fixture(self):
        case=fixtures.CacheJobTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def start(self,case,kind=sqlite3.Connection):
        case.view=cache_jobs.View(False,CUTOFF)
        writer=case.writer(kind)
        result=case.run_job(writer,'initial',None)
        self.parity(case,result.state.queue)
        return writer

    def parity(self,case,packet):
        scope=packet.scope
        self.assertEqual(packet.count_values(),queue_store.count_values(case.connection,scope.settings,scope.cutoff,
            include_filtered=scope.include_filtered))
        query=queue_store.plan(scope.settings,view='today',include_filtered=scope.include_filtered,cutoff=scope.cutoff)
        cursor=case.connection.execute(query.base+''' SELECT queue_until,MIN(queue_until=queue_time)
            FROM eligible WHERE is_local=0 AND queue_until IS NOT NULL
            GROUP BY queue_until ORDER BY queue_until LIMIT 1''',query.arguments)
        try:row=cursor.fetchone()
        finally:cursor.close()
        expected=handoff.Boundary(row[0],bool(row[1])) if row else None
        self.assertEqual(packet.boundary,expected)

    def action(self,case,writer,key,item,flag,value,*,view=None):
        with mock.patch.object(handoff,'_next_boundary',wraps=handoff._next_boundary) as full:
            result=case.run_job(writer,key,flag_writes.freeze(item['_source_id'],item,flag,value,dashboard.item_id),view=view)
        self.assertTrue(result.value.applied.value)
        self.parity(case,result.state.queue)
        return result.state.queue,full.call_count

    def seed_dates(self,case):
        dashboard.cache_items(case.connection,'a',[post('First',published='2026-10-16T19:00:00Z'),
            post('Second',published='2026-10-16T21:00:00Z')],30)
        dashboard.cache_items(case.connection,'mail',[post('Earlier',published='2026-10-16T12:00:00Z')],30)

    def test_unaffected_global_expiry_avoids_full_forecast_for_save_and_hide_both_directions(self):
        case=self.fixture()
        self.seed_dates(case)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        for number,(flag,value) in enumerate((('saved',True),('saved',False),('hidden',True),('hidden',False))):
            packet,calls=self.action(case,writer,str(number),item,flag,value)
            self.assertEqual(calls,0)
            self.assertEqual(packet.boundary,handoff.Boundary(CUTOFF+12*3600,True))

    def test_boundary_certificate_matches_all_343_empty_time_and_inclusivity_combinations(self):
        choices=[None,*[handoff.Boundary(CUTOFF+offset,inclusive)
            for offset in (1,2,3) for inclusive in (False,True)]]
        def union(*bounds):
            present=[bound for bound in bounds if bound is not None]
            if not present:return None
            cutoff=min(bound.cutoff for bound in present)
            return handoff.Boundary(cutoff,all(bound.inclusive for bound in present if bound.cutoff==cutoff))
        for unaffected in choices:
            for before in choices:
                for after in choices:
                    delta=SimpleNamespace(base=SimpleNamespace(boundary=union(unaffected,before)),
                        boundary=before,boundary_known=True,restriction='owned',arguments=())
                    expected=union(unaffected,after)
                    with self.subTest(unaffected=unaffected,before=before,after=after), \
                            mock.patch.object(handoff,'_boundary',return_value=after), \
                            mock.patch.object(handoff,'_next_boundary',return_value=expected) as fallback:
                        self.assertEqual(handoff._delta_boundary(None,None,delta),expected)
                        self.assertLessEqual(fallback.call_count,1)

    def test_removing_the_earliest_item_uses_full_fallback_and_unhide_can_restore_an_earlier_one(self):
        case=self.fixture()
        self.seed_dates(case)
        writer=self.start(case)
        item=next(row for row in dashboard.cached_items(case.connection,'mail') if row['title']=='Earlier')
        hidden,calls=self.action(case,writer,'hide',item,'hidden',True)
        self.assertEqual(calls,1)
        self.assertEqual(hidden.boundary,handoff.Boundary(CUTOFF+19*3600,True))
        visible,calls=self.action(case,writer,'unhide',item,'hidden',False)
        self.assertEqual(calls,0)
        self.assertEqual(visible.boundary,handoff.Boundary(CUTOFF+12*3600,True))

    def test_exact_and_day_only_ties_recompute_when_exclusive_member_disappears(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'a',[post('First',published='2026-10-16'),
            post('Second',published='2026-10-17T00:00:00Z')],30)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        hidden,calls=self.action(case,writer,'hide-day',item,'hidden',True)
        self.assertEqual(calls,1)
        self.assertEqual(hidden.boundary,handoff.Boundary(CUTOFF+86400,True))
        self.assertTrue(hidden.valid_for(replace(hidden.scope,cutoff=CUTOFF+86400)))
        visible,calls=self.action(case,writer,'unhide-day',item,'hidden',False)
        self.assertEqual(calls,0)
        self.assertEqual(visible.boundary,handoff.Boundary(CUTOFF+86400,False))
        self.assertFalse(visible.valid_for(replace(visible.scope,cutoff=CUTOFF+86400)))

    def test_duplicate_peer_keeps_the_affected_expiry_but_removing_both_falls_back(self):
        case=self.fixture()
        shared='https://fixture.invalid/duplicate'
        dashboard.cache_items(case.connection,'a',[post('First',url=shared,published='2026-10-17T00:00:00Z')],30)
        dashboard.cache_items(case.connection,'b',[post('Company raises $2B',url=shared,published='2026-10-16')],30)
        writer=self.start(case)
        first=next(row for row in dashboard.cached_items(case.connection,'a') if row['title']=='First')
        peer=next(row for row in dashboard.cached_items(case.connection,'b') if row['title'].startswith('Company'))
        one,calls=self.action(case,writer,'hide-exact',first,'hidden',True)
        self.assertEqual(calls,0)
        self.assertEqual(one.boundary,handoff.Boundary(CUTOFF+86400,False))
        neither,calls=self.action(case,writer,'hide-peer',peer,'hidden',True)
        self.assertEqual(calls,1)
        self.assertIsNone(neither.boundary)

    def test_saved_filtered_exception_can_add_and_remove_the_earliest_expiry(self):
        case=self.fixture()
        self.seed_dates(case)
        dashboard.cache_items(case.connection,'a',[post('First',author='configured',published='2026-10-16T01:00:00Z')],30)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        saved,calls=self.action(case,writer,'save',item,'saved',True)
        self.assertEqual(calls,0)
        self.assertEqual(saved.boundary,handoff.Boundary(CUTOFF+3600,True))
        unsaved,calls=self.action(case,writer,'unsave',item,'saved',False)
        self.assertEqual(calls,1)
        self.assertEqual(unsaved.boundary,handoff.Boundary(CUTOFF+12*3600,True))

    def test_no_dated_members_and_local_dates_do_not_invent_an_expiry(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'local',[post('Local',published='2026-10-16T00:00:01Z')],30)
        writer=self.start(case)
        local=dashboard.cached_items(case.connection,'local')[0]
        for number,(flag,value) in enumerate((('saved',True),('saved',False),('hidden',True),('hidden',False))):
            packet,calls=self.action(case,writer,str(number),local,flag,value)
            self.assertEqual(calls,0)
            self.assertIsNone(packet.boundary)

    def test_unhide_can_create_the_first_global_expiry(self):
        case=self.fixture()
        dashboard.cache_items(case.connection,'a',[post('First',published='2026-10-16T01:00:00Z')],30)
        item=dashboard.cached_items(case.connection,'a')[0]
        dashboard.set_item_flag(case.connection,'a',item,'hidden',True)
        writer=self.start(case)
        packet,calls=self.action(case,writer,'first-expiry',item,'hidden',False)
        self.assertEqual(calls,0)
        self.assertEqual(packet.boundary,handoff.Boundary(CUTOFF+3600,True))

    def test_failed_before_hint_keeps_the_valid_save_and_full_fallback(self):
        case=self.fixture()
        self.seed_dates(case)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        original=handoff._boundary
        def fail(connection,scope,restriction='',arguments=(),**kwargs):
            if restriction:raise sqlite3.OperationalError('owned targeted forecast unavailable')
            return original(connection,scope,restriction,arguments,**kwargs)
        with mock.patch.object(handoff,'_boundary',fail):
            packet,calls=self.action(case,writer,'save',item,'saved',True)
        self.assertEqual(calls,1)
        self.assertEqual(case.connection.execute("SELECT saved FROM items WHERE source_id='a' AND item_id=?",(item['_item_id'],)).fetchone()[0],1)

    def test_failed_postcommit_forecast_keeps_the_confirmed_save_and_observe_recovers(self):
        case=self.fixture()
        self.seed_dates(case)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        original=handoff._boundary
        calls=[]
        def fail_second(connection,scope,restriction='',arguments=(),**kwargs):
            if restriction:
                calls.append(1)
                if len(calls)==2:raise sqlite3.OperationalError('owned postcommit forecast failure')
            return original(connection,scope,restriction,arguments,**kwargs)
        # Keep this fault after commit, not in optional preparation/fallback.
        with mock.patch.object(case.owner,'prepare',lambda *args,**kwargs:None), \
             mock.patch.object(handoff,'_boundary',fail_second):
            self.assertTrue(case.owner.submit(writer,'save',flag_writes.freeze('a',item,'saved',True,dashboard.item_id),case.view))
            result=case.results(writer)[0]
        self.assertEqual(result.outcome,'committed')
        self.assertTrue(result.value.applied.value)
        self.assertTrue(result.state_error)
        self.assertIsNone(result.state)
        recovered=case.run_job(writer,'observe',None)
        self.assertEqual(recovered.state.queue.mark,result.value.applied.mark)
        self.parity(case,recovered.state.queue)
        self.assertEqual(case.connection.execute('SELECT SUM(saved) FROM items').fetchone()[0],1)

    def test_targeted_forecast_does_not_read_original_article_json_or_summaries(self):
        case=self.fixture()
        self.seed_dates(case)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        packet=case.run_job(writer,'observe',None).state.queue
        def authorize(action,table,column,*args):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'} else sqlite3.SQLITE_OK
        case.connection.set_authorizer(authorize)
        try:
            boundary=handoff._boundary(case.connection,packet.scope,handoff._FLAG_STORIES,
                (json.dumps((('a',item['_item_id']),)),))
        finally:case.connection.set_authorizer(None)
        self.assertEqual(boundary,handoff.Boundary(CUTOFF+19*3600,True))

    def test_native_work_for_save_hide_does_not_scale_with_unrelated_dated_history(self):
        work=[]
        for size in (100,2100):
            case=self.fixture()
            self.seed_dates(case)
            dashboard.cache_items(case.connection,'mail',[post(f'Other {index}',published='2026-10-16T12:00:00Z') for index in range(size)],30)
            steps=[]
            class Connection(sqlite3.Connection):
                def __init__(inner,*args,**kwargs):
                    super().__init__(*args,**kwargs)
                    inner.set_progress_handler(lambda:steps.append(1) or 0,100)
            writer=self.start(case,Connection)
            item=dashboard.cached_items(case.connection,'a')[0]
            values=[]
            for number,(flag,value) in enumerate((('saved',True),('saved',False),('hidden',True),('hidden',False))):
                steps.clear()
                command=flag_writes.freeze('a',item,flag,value,dashboard.item_id)
                result=case.run_job(writer,str(number),command)
                values.append(len(steps))
                self.parity(case,result.state.queue)
            work.append(values)
            self.assertTrue(writer.close(2))
        for first,second in zip(*work):self.assertLessEqual(second,first*1.5+40,work)

    def test_broad_duplicate_scope_uses_one_full_forecast_not_two_targeted_scans(self):
        case=self.fixture()
        shared='https://fixture.invalid/shared'
        dashboard.cache_items(case.connection,'a',[post('First',url=shared,published='2026-10-16T19:00:00Z')],30)
        dashboard.cache_items(case.connection,'mail',[post(f'Peer {index}',url=shared,
            published='2026-10-16T12:00:00Z') for index in range(250)],30)
        writer=self.start(case)
        item=dashboard.cached_items(case.connection,'a')[0]
        original=handoff._boundary
        restrictions=[]
        def track(connection,scope,restriction='',arguments=(),**kwargs):
            restrictions.append(restriction)
            return original(connection,scope,restriction,arguments,**kwargs)
        with mock.patch.object(handoff,'_boundary',track):
            packet,calls=self.action(case,writer,'dense',item,'hidden',True)
        self.assertEqual(calls,1)
        self.assertEqual(restrictions,[''])

    def test_mixed_mutations_filters_duplicates_and_clock_changes_match_full_oracles(self):
        case=self.fixture()
        case.sources[0].update(exclude_title_terms=json.dumps(['meme',"quote'?"]),exclude_categories='["meme"]')
        for identity in ('a','b','mail','local'):
            dashboard.cache_items(case.connection,identity,[post(f'{identity} {index}',
                url='https://fixture.invalid/shared/'+str(index%3),
                author='configured' if index==1 else 'other',categories='["meme"]' if index==2 else '[]',
                published=('', '2026-10-16', '2026-10-17T00:00:00Z', '2026-10-15T01:00:00Z')[index%4])
                for index in range(6)],30)
        case.settings=queue_store.policies(case.sources,dashboard.filter_values)
        case.owner=cache_jobs.Jobs(cache_jobs.Catalog.freeze(case.sources,case.settings,dashboard.filter_values),case.helpers)
        writer=self.start(case)
        items=[row for identity in ('a','b','mail','local') for row in dashboard.cached_items(case.connection,identity)]
        randomizer=random.Random(915)
        for number in range(60):
            item=randomizer.choice(items)
            flag=randomizer.choice(('read','saved','hidden'))
            view=cache_jobs.View(number%3==0,randomizer.choice((CUTOFF-1,CUTOFF,CUTOFF+86400,CUTOFF+86401)))
            self.action(case,writer,str(number),item,flag,bool(randomizer.getrandbits(1)),view=view)


if __name__=='__main__':unittest.main()
