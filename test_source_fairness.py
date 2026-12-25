"""Worker CPU fairness preserves complete preparation and foreground semantics."""
import contextlib
import hashlib
import json
import threading
import time
import unittest
from unittest import mock

import item_cache
import dashboard
from benchmarks import refresh_contention as probe
from item_store import BodyReference


SOURCE={'id':'fixture','title':'Fixture','type':'rss','url':'https://fixture.invalid/feed'}


def rows(count=5):
    return [{'title':f'Own "α" {i}','url':f'https://fixture.invalid/{i}',
             'body':f'<p>OWN_{i}_COMPLETE_END</p>','published':'2026-10-11',
             '_kind':'release-note','_note_digest':hashlib.sha256(str(i).encode()).hexdigest()}
            for i in range(count)]


class SourceFairnessTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_synchronous_callers_never_check_a_deadline_or_pause(self):
        data=rows()
        expected=dashboard.prepare_cache_items('fixture',data)
        with mock.patch.object(dashboard.time,'monotonic',side_effect=AssertionError('synchronous timer')), \
             mock.patch.object(dashboard.time,'sleep',side_effect=AssertionError('synchronous pause')):
            self.assertEqual(dashboard.prepare_cache_items('fixture',data),expected)

    def test_short_cooperative_batch_does_not_pause_per_record(self):
        data=rows()
        expected=dashboard.prepare_cache_items('fixture',data)
        with mock.patch.object(dashboard.time,'monotonic',return_value=0), \
             mock.patch.object(dashboard.time,'sleep') as pause:
            self.assertEqual(dashboard.prepare_cache_items('fixture',data,cooperative=True),expected)
            pause.assert_not_called()

    def test_pause_budget_resets_between_complete_rows_without_changing_ids_notes_or_bytes(self):
        data=rows()
        original=json.dumps(data)
        identities={2:'preserved-identity'}
        expected=dashboard.prepare_cache_items('fixture',data,identities)
        quantum=dashboard.SOURCE_PREPARE_BURST_SECONDS
        clock=[0,quantum/2,quantum*1.1,quantum*1.1,quantum*1.5,
               quantum*2.2,quantum*2.2,quantum*2.3]
        with mock.patch.object(dashboard.time,'monotonic',side_effect=clock), \
             mock.patch.object(dashboard.time,'sleep') as pause:
            actual=dashboard.prepare_cache_items('fixture',data,identities,cooperative=True)
        self.assertEqual(actual,expected)
        self.assertEqual(json.dumps(data),original)
        self.assertEqual(pause.call_args_list,[mock.call(dashboard.SOURCE_PREPARE_PAUSE_SECONDS)]*2)

    def test_empty_cooperative_snapshot_does_not_pause(self):
        with mock.patch.object(dashboard.time,'monotonic',return_value=0), \
             mock.patch.object(dashboard.time,'sleep') as pause:
            self.assertEqual(len(dashboard.prepare_cache_items('fixture',[],cooperative=True)),0)
            pause.assert_not_called()

    def test_finished_single_record_returns_without_a_pointless_final_pause(self):
        with mock.patch.object(dashboard.time,'monotonic',side_effect=[0,100]), \
             mock.patch.object(dashboard.time,'sleep') as pause:
            self.assertEqual(len(dashboard.prepare_cache_items('fixture',rows(1),cooperative=True)),1)
            pause.assert_not_called()

    def test_projected_bodies_are_rejected_before_cooperative_clocks_or_store_access(self):
        body_store=mock.Mock()
        data=[{'_body_ref':BodyReference(body_store,'fixture','id','digest','canonical')}]
        with mock.patch.object(dashboard.time,'monotonic',side_effect=AssertionError('timer before validation')), \
             self.assertRaisesRegex(ValueError,'body references'):
            dashboard.prepare_cache_items('fixture',data,cooperative=True)
        body_store.read.assert_not_called()

    def test_worker_wrapper_opts_in_and_preserves_all_refresh_state(self):
        data=rows(1)
        update=dashboard.SourceRefresh(data,'key','"etag"','date','attempt','complete-digest')
        original=dashboard.prepare_cache_items
        with mock.patch.object(dashboard,'refresh_source',return_value=update), \
             mock.patch.object(item_cache,'prepare_cache_items',wraps=original) as prepare:
            actual=dashboard.refresh_prepared_source(SOURCE,{'etag':'previous'},force=True)
        prepare.assert_called_once_with('fixture',data,cooperative=True)
        self.assertEqual(actual[1:],update[1:])
        self.assertEqual(actual.items[:],data)

    def test_preparation_failure_cannot_publish_partial_rows_or_change_cached_flags(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,'fixture',rows(1))
            with connection:
                connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            before=connection.execute('SELECT * FROM items').fetchall()
            original=dashboard.item_summary
            def summarize(item):
                if item['title']==rows()[1]['title']:
                    raise ValueError('controlled preparation failure')
                return original(item)
            with mock.patch.object(item_cache,'item_summary',summarize), \
                 self.assertRaisesRegex(ValueError,'controlled preparation'):
                dashboard.prepare_cache_items('fixture',rows(),cooperative=True)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)

    def test_actual_worker_pauses_off_main_thread_finishes_all_rows_and_closes_without_sql(self):
        data=probe.pressure_items(count=80)
        expected=dashboard.prepare_cache_items('fixture',data)
        main_thread=threading.get_ident()
        native_sleep=time.sleep
        pauses=[]
        def pause(seconds):
            self.assertNotEqual(threading.get_ident(),main_thread)
            pauses.append(seconds)
            native_sleep(seconds)
        worker=dashboard.BackgroundWorker()
        try:
            with mock.patch.object(dashboard,'refresh_source',return_value=dashboard.SourceRefresh(data)), \
                 mock.patch.object(dashboard.sqlite3,'connect',side_effect=AssertionError('worker SQL')), \
                 mock.patch.object(dashboard.time,'sleep',pause):
                self.assertTrue(worker.submit(('refresh','fixture'),dashboard.refresh_prepared_source,SOURCE))
                results=[]
                deadline=time.monotonic()+3
                while not results and time.monotonic()<deadline:
                    results=worker.poll()
                    if not results:
                        native_sleep(.001)
                self.assertTrue(results,'worker did not finish')
                self.assertEqual(results[0].error,'')
                self.assertEqual(results[0].value.items,expected)
            self.assertTrue(pauses)
            self.assertTrue(all(value==dashboard.SOURCE_PREPARE_PAUSE_SECONDS for value in pauses))
        finally:
            worker.close()
            for thread in worker.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_source_fetches_overlap_but_cpu_preparation_is_serial_and_all_results_finish(self):
        native_lock=threading.Lock()
        attempts,entered=[],[]
        both_attempted,first_entered,release=threading.Event(),threading.Event(),threading.Event()
        fetch_barrier=threading.Barrier(2)
        class ObservedLock:
            def __enter__(self):
                attempts.append(threading.get_ident())
                if len(attempts)==2:
                    both_attempted.set()
                native_lock.acquire()
                return self
            def __exit__(self,*args):
                native_lock.release()
        def fetch(source,*args,**kwargs):
            fetch_barrier.wait(2)  # Deadlocks if the CPU lock covers fetching.
            return dashboard.SourceRefresh(rows(1))
        original=dashboard.prepare_cache_items
        def prepare(*args,**kwargs):
            entered.append(threading.get_ident())
            first_entered.set()
            if not release.wait(2):
                raise AssertionError('controlled preparation gate timed out')
            return original(*args,**kwargs)
        worker=dashboard.BackgroundWorker(concurrency=2,max_pending=2)
        try:
            with mock.patch.object(item_cache,'_source_prepare_lock',ObservedLock()), \
                 mock.patch.object(dashboard,'refresh_source',fetch), \
                 mock.patch.object(item_cache,'prepare_cache_items',prepare):
                for identity in ('a','b'):
                    self.assertTrue(worker.submit(('refresh',identity),dashboard.refresh_prepared_source,{**SOURCE,'id':identity}))
                self.assertTrue(first_entered.wait(2))
                self.assertTrue(both_attempted.wait(2))
                self.assertEqual(len(entered),1,'waiting source entered CPU preparation')
                release.set()
                results=[]
                deadline=time.monotonic()+2
                while len(results)<2 and time.monotonic()<deadline:
                    results.extend(worker.poll())
                    time.sleep(.001)
                self.assertEqual(len(results),2)
                self.assertEqual({result.value.items.source_id for result in results},{'a','b'})
                self.assertTrue(all(not result.error for result in results))
                self.assertEqual(len(entered),2)
        finally:
            release.set()
            worker.close()
            for thread in worker.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())


class FairnessProbeContracts(unittest.TestCase):
    def test_probe_rejects_repeated_cold_page_reads_even_when_cells_still_match(self):
        original=dashboard.queue_store.QueueRows.__getitem__
        def uncached(rows,*args,**kwargs):
            store=rows.store
            if store.connection.probe_active=='draw':
                store._pages.clear()
                store._page_edges.clear()
                store._bytes=0
            return original(rows,*args,**kwargs)
        with mock.patch.object(dashboard.queue_store.QueueRows,'__getitem__',uncached), \
             self.assertRaisesRegex(AssertionError,'one-page fixture'):
            probe.probe(24,3,1)

    def test_attribution_and_cooperative_pressure_preserve_pages_frames_archive_and_cleanup(self):
        control=probe.probe(24,3,1,busy=1)
        current=probe.probe(24,3,1,busy=1,cooperative=True,attribute_pages=True)
        self.assertEqual(control['frames'],current['frames'])
        self.assertEqual(control['archive_sha256'],current['archive_sha256'])
        self.assertEqual({part['part'] for part in current['page_parts']},{'load_keys','page_cost'})
        for result in (control,current):
            self.assertTrue(result['all_workers_closed'] and result['full_count_parity'] and result['flags_unchanged'])
            self.assertLessEqual(result['samples'][0]['page_queries'],1)
            self.assertGreater(sum(result['background_preparations']),0)

    def test_fixed_work_cost_checks_full_byte_parity_and_finite_fixture_bounds(self):
        with mock.patch.object(probe,'pressure_items',side_effect=AssertionError('fixture created')):
            for count in (0,11,True,float('nan')):
                with self.subTest(count=count),self.assertRaises(ValueError):
                    probe.preparation_cost(count)
        reports=probe.preparation_cost(1)
        self.assertEqual(len(reports),4)
        for name in ('small','bulk'):
            cases=[row for row in reports if row['fixture']==name]
            self.assertEqual({row['cooperative'] for row in cases},{False,True})
            self.assertEqual(len({row['complete_sha256'] for row in cases}),1)


if __name__=='__main__':
    unittest.main()
