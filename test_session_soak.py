"""Offline workload-tool contracts; metrics are not native UI/RAM guarantees."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from benchmarks import session_soak as soak
import item_cache
import dashboard


class SessionProbeContracts(unittest.TestCase):
    def test_context_timer_measures_entry_not_construction_body_or_exit(self):
        times=soak.OperationTimes()
        events=[]
        value=soak.ui_writes.Frame(False)
        @contextlib.contextmanager
        def frame():
            events.append('enter')
            try:yield value
            finally:events.append('exit')
        measured=times.wrap_context('snapshot_frame_enter',frame,
            state=lambda value:'snapshot_ready' if value.ready else 'snapshot_not_ready')
        pending=measured()
        self.assertEqual(events,[])
        self.assertEqual(times.report()['operation_work']['snapshot_frame_enter'],{'samples_total':0})
        times.begin('j')
        with mock.patch.object(soak.time,'perf_counter',side_effect=(1,1.002)), \
             mock.patch.object(soak.time,'thread_time',side_effect=(2,2.001)):
            with pending as entered:
                self.assertIs(entered,value)
                events.append('body')
        times.finish(200,focus='items',source='fixture')
        event=times.report()['worst_key_turn']
        self.assertEqual(events,['enter','body','exit'])
        self.assertEqual(event['operations'],{'snapshot_frame_enter':{'calls':1,'inclusive_ms':2}})
        self.assertEqual(event['operation_thread_cpu_ms'],{'snapshot_frame_enter':1})
        self.assertEqual(event['states'],{'snapshot_not_ready':1})
        self.assertIn('excludes context body/exit',times.report()['scope'])

    def test_context_timer_preserves_entry_failure_without_recording_ready_state(self):
        times=soak.OperationTimes()
        events=[]
        @contextlib.contextmanager
        def frame():
            events.append('enter')
            raise ValueError('entry failed')
            yield
        measured=times.wrap_context('snapshot_frame_enter',frame,state=lambda _:'snapshot_ready')
        times.begin('j')
        with self.assertRaisesRegex(ValueError,'entry failed'):
            with measured():self.fail('failed context entered')
        times.finish(100,focus='items',source='fixture')
        self.assertEqual(events,['enter'])
        event=times.report()['worst_key_turn']
        self.assertEqual(event['states'],{})
        self.assertEqual(event['operations']['snapshot_frame_enter']['calls'],1)

    def test_context_timer_preserves_body_failure_and_cleanup(self):
        times=soak.OperationTimes()
        events=[]
        @contextlib.contextmanager
        def frame():
            try:yield 42
            finally:events.append('closed')
        measured=times.wrap_context('snapshot_frame_enter',frame)
        with self.assertRaisesRegex(ValueError,'body failed'):
            with measured() as value:
                self.assertEqual(value,42)
                raise ValueError('body failed')
        self.assertEqual(events,['closed'])
        self.assertEqual(times.report()['operation_work']['snapshot_frame_enter']['samples_total'],1)

    def test_context_timer_preserves_original_exception_suppression(self):
        times=soak.OperationTimes()
        events=[]
        @contextlib.contextmanager
        def frame():
            try:yield 42
            except ValueError:events.append('suppressed')
        measured=times.wrap_context('snapshot_frame_enter',frame)
        with measured():raise ValueError('handled by original context')
        self.assertEqual(events,['suppressed'])

    def test_worker_context_does_not_pollute_owner_measurements_or_state(self):
        times=soak.OperationTimes()
        events,errors=[],[]
        @contextlib.contextmanager
        def frame():
            try:yield 42
            finally:events.append('closed')
        def forbidden_state(_):raise AssertionError('worker state observer')
        measured=times.wrap_context('snapshot_frame_enter',frame,state=forbidden_state)
        times.begin('j')
        def worker():
            try:
                with measured() as value:events.append(value)
                times.mark('worker_state')
            except Exception as error:errors.append(error)
        with mock.patch.object(soak.time,'perf_counter',side_effect=AssertionError('worker wall timer')):
            thread=threading.Thread(target=worker)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive())
        times.finish(100,focus='items',source='fixture')
        self.assertEqual(errors,[])
        self.assertEqual(events,[42,'closed'])
        self.assertEqual(times.report()['operation_work']['snapshot_frame_enter'],{'samples_total':0})
        self.assertEqual(times.report()['worst_key_turn']['states'],{})

    def test_state_counts_are_owned_copied_and_cleared_at_each_key(self):
        times=soak.OperationTimes(slow_limit=1)
        times.mark('idle')
        times.begin('j')
        times.mark('snapshot_not_ready')
        times.mark('snapshot_not_ready')
        times.mark('status_refresh_before_full_draw')
        times.finish(100,focus='items',source='fixture')
        self.assertEqual(times.states,{})
        times.begin('k')
        times.mark('snapshot_ready')
        times.finish(50,focus='items',source='fixture')
        report=times.report()
        self.assertEqual(report['worst_key_turn']['states'],{
            'snapshot_not_ready':2,'status_refresh_before_full_draw':1})
        self.assertEqual(report['slow_key_turns'][0]['states'],{'snapshot_ready':1})
        times.begin('x')
        times.mark('cancelled')
        times.stop()
        times.mark('stopped')
        self.assertEqual(times.states,{})
        json.dumps(report)

    def test_stopped_context_still_enters_and_closes_without_measurement(self):
        times=soak.OperationTimes()
        events=[]
        @contextlib.contextmanager
        def frame():
            try:yield 42
            finally:events.append('closed')
        measured=times.wrap_context('snapshot_frame_enter',frame,state=lambda _:'snapshot_ready')
        times.begin('j')
        times.stop()
        with mock.patch.object(soak.time,'perf_counter',side_effect=AssertionError('stopped timer')):
            with measured() as value:self.assertEqual(value,42)
        self.assertEqual(events,['closed'])
        self.assertEqual(times.states,{})
        self.assertEqual(times.report()['operation_work']['snapshot_frame_enter'],{'samples_total':0})

    def test_whole_key_cpu_is_separate_from_wall_time_and_includes_unwrapped_owner_work(self):
        times=soak.OperationTimes()
        with mock.patch.object(soak.time,'thread_time',side_effect=(3,3.002)):
            times.begin('j')
            times.finish(100,focus='items',source='fixture')
        report=times.report()
        self.assertEqual(report['worst_key_turn']['milliseconds'],100)
        self.assertEqual(report['worst_key_turn']['key_thread_cpu_ms'],2)
        self.assertEqual(report['worst_key_turn']['operation_thread_cpu_ms'],{})
        self.assertEqual(report['key_thread_cpu_work']['samples_total'],1)
        self.assertEqual(report['key_thread_cpu_work']['session_max_ms'],2)
        self.assertIsNone(times.key_cpu_started)
        json.dumps(report)

    def test_whole_key_cpu_does_not_sum_nested_operation_samples(self):
        times=soak.OperationTimes()
        parent=times.wrap('parent',times.wrap('child',lambda:42))
        with mock.patch.object(soak.time,'thread_time',side_effect=(1,1.001,1.002,1.003,1.004,1.006)), \
             mock.patch.object(soak.time,'perf_counter',side_effect=(1,1.001,1.003,1.004)):
            times.begin('j')
            self.assertEqual(parent(),42)
            times.finish(10,focus='items',source='fixture')
        event=times.report()['worst_key_turn']
        self.assertEqual(event['key_thread_cpu_ms'],6)
        self.assertEqual(event['operation_thread_cpu_ms'],{'parent':3,'child':1})

    def test_idle_or_stopped_key_windows_take_no_cpu_sample(self):
        times=soak.OperationTimes()
        with mock.patch.object(soak.time,'thread_time',side_effect=AssertionError('idle CPU clock')):
            times.finish(100,focus='items',source='fixture')
        with mock.patch.object(soak.time,'thread_time',return_value=1): times.begin('j')
        times.stop()
        with mock.patch.object(soak.time,'thread_time',side_effect=AssertionError('stopped CPU clock')):
            times.begin('k')
            times.finish(100,focus='items',source='fixture')
        self.assertEqual(times.report()['key_thread_cpu_work'],{'samples_total':0})
        self.assertIsNone(times.key_cpu_started)

    def test_replaced_key_window_measures_only_the_new_packet(self):
        times=soak.OperationTimes()
        with mock.patch.object(soak.time,'thread_time',side_effect=(1,2,2.003)):
            times.begin('j')
            times.begin('k')
            times.finish(20,focus='items',source='fixture')
        report=times.report()
        self.assertEqual(report['worst_key_turn']['generated_raw_key'],repr('k'))
        self.assertEqual(report['worst_key_turn']['key_thread_cpu_ms'],3)
        self.assertEqual(report['key_thread_cpu_work']['samples_total'],1)

    def test_whole_key_cpu_tail_is_bounded_without_forgetting_the_maximum(self):
        times=soak.OperationTimes(limit=2)
        for duration in (100,1,2,3):
            with mock.patch.object(soak.time,'thread_time',side_effect=(1,1+duration/1000)):
                times.begin('j')
                times.finish(duration+1,focus='items',source='fixture')
        self.assertEqual(times.report()['key_thread_cpu_work'],{'samples_total':4,'samples_retained':2,
            'tail_median_ms':2.5,'tail_p95_ms':3,'session_max_ms':100})

    def test_worker_cannot_replace_or_finish_the_owner_key_window(self):
        times=soak.OperationTimes()
        with mock.patch.object(soak.time,'thread_time',return_value=3): times.begin('j')
        errors=[]
        def work():
            try:
                times.begin('k')
                times.finish(1000,focus='items',source='fixture')
            except Exception as error: errors.append(error)
        with mock.patch.object(soak.time,'thread_time',side_effect=AssertionError('worker CPU clock')):
            thread=threading.Thread(target=work)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors,[])
        with mock.patch.object(soak.time,'thread_time',return_value=3.004): times.finish(10,focus='items',source='fixture')
        self.assertEqual(times.report()['worst_key_turn']['generated_raw_key'],repr('j'))
        self.assertEqual(times.report()['worst_key_turn']['key_thread_cpu_ms'],4)

    def test_worker_calls_do_not_pollute_ui_timings_or_the_active_key_turn(self):
        times = soak.OperationTimes()
        values, errors = [], []
        function = times.wrap('worker', lambda: 42)
        times.begin('j')
        def work():
            try:
                values.append(function())
            except Exception as error:
                errors.append(error)
        with mock.patch.object(soak.time, 'perf_counter', side_effect=AssertionError('worker UI timer')):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive())
        self.assertEqual(values, [42])
        self.assertEqual(errors, [])
        times.finish(1, focus='items', source='fixture')
        self.assertEqual(times.report()['operation_work']['worker'], {'samples_total': 0})
        self.assertEqual(times.report()['worst_key_turn']['operations'], {})

    def test_timing_window_is_bounded_without_losing_session_maximum(self):
        values = soak.WorkTimes(limit=3)
        values.add(1000)
        for _ in range(10):
            values.add(1)
        self.assertEqual(values.report(), {'samples_total': 11, 'samples_retained': 3,
            'tail_median_ms': 1, 'tail_p95_ms': 1, 'session_max_ms': 1000})

    def test_empty_timing_window_has_no_invented_samples(self):
        self.assertEqual(soak.WorkTimes().report(), {'samples_total': 0})

    def test_operation_timer_preserves_return_values_and_failures(self):
        times = soak.OperationTimes()
        def compute(value):
            if value < 0:
                raise ValueError('failure')
            return value+1
        function = times.wrap('compute', compute)
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(1, 1.005, 2, 2.010)):
            self.assertEqual(function(2), 3)
            with self.assertRaisesRegex(ValueError, 'failure'):
                function(-1)
        self.assertEqual(function.__name__, 'compute')
        self.assertEqual(times.report()['operation_work']['compute']['samples_total'], 2)
        self.assertEqual(times.report()['operation_work']['compute']['session_max_ms'], 10)

    def test_nested_operation_timings_are_inclusive_not_double_counted_as_turn_time(self):
        times = soak.OperationTimes()
        child = times.wrap('child', lambda: 42)
        parent = times.wrap('parent', child)
        times.begin('\x1b[C')
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(1, 1.001, 1.003, 1.005)):
            self.assertEqual(parent(), 42)
        times.finish(7, focus='preview', source='fixture-0')
        worst = times.report()['worst_key_turn']
        self.assertEqual(worst['milliseconds'], 7)
        self.assertEqual(worst['generated_raw_key'], repr('\x1b[C'))
        self.assertEqual(worst['operations'], {'parent': {'calls': 1, 'inclusive_ms': 5},
                                              'child': {'calls': 1, 'inclusive_ms': 2}})
        self.assertIn('must not be summed', times.report()['scope'])
        json.dumps(times.report())

    def test_cpu_attribution_separates_owner_work_from_elapsed_time(self):
        times = soak.OperationTimes()
        function = times.wrap('source_count', lambda: 42)
        times.begin('j')
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(1, 1.1)), \
             mock.patch.object(soak.time, 'thread_time', side_effect=(3, 3.002)):
            self.assertEqual(function(), 42)
        times.finish(105, focus='items', source='fixture-0')
        report = times.report()
        self.assertEqual(report['worst_key_turn']['operations']['source_count']['inclusive_ms'], 100)
        self.assertEqual(report['worst_key_turn']['operation_thread_cpu_ms'], {'source_count': 2})
        self.assertEqual(report['operation_thread_cpu_work']['source_count']['session_max_ms'], 2)
        self.assertIn('calling-thread CPU', report['scope'])
        json.dumps(report)

    def test_nested_cpu_measurements_remain_inclusive(self):
        times = soak.OperationTimes()
        parent = times.wrap('parent', times.wrap('child', lambda: 42))
        times.begin('j')
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(1, 1.001, 1.003, 1.005)), \
             mock.patch.object(soak.time, 'thread_time', side_effect=(3, 3.001, 3.003, 3.004)):
            self.assertEqual(parent(), 42)
        times.finish(7, focus='preview', source='fixture-0')
        self.assertEqual(times.report()['worst_key_turn']['operation_thread_cpu_ms'], {'parent': 4, 'child': 2})

    def test_cpu_windows_and_idle_turns_are_bounded_without_forgetting_session_maximum(self):
        times = soak.OperationTimes(limit=3, slow_limit=2)
        function = times.wrap('operation', lambda: None)
        for duration in (1000, 1, 2, 3, 4):
            with mock.patch.object(soak.time, 'perf_counter', side_effect=(0, duration/1000)), \
                 mock.patch.object(soak.time, 'thread_time', side_effect=(0, duration/1000)):
                function()
        times.begin('j')
        times.finish(1, focus='items', source='fixture-0')
        report = times.report()
        self.assertEqual(report['worst_key_turn']['operation_thread_cpu_ms'], {})
        self.assertEqual(report['operation_thread_cpu_work']['operation']['samples_retained'], 3)
        self.assertEqual(report['operation_thread_cpu_work']['operation']['session_max_ms'], 1000)
        self.assertEqual(times.cpu_turn, {})

    def test_cpu_measurement_preserves_errors_and_stops_with_wall_measurement(self):
        times = soak.OperationTimes()
        def failure():
            raise ValueError('owned failure')
        function = times.wrap('operation', failure)
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(0, .005)), \
             mock.patch.object(soak.time, 'thread_time', side_effect=(0, .002)):
            with self.assertRaisesRegex(ValueError, 'owned failure'):
                function()
        times.begin('j')
        times.stop()
        with mock.patch.object(soak.time, 'perf_counter', side_effect=AssertionError('wall after stop')), \
             mock.patch.object(soak.time, 'thread_time', side_effect=AssertionError('CPU after stop')):
            with self.assertRaisesRegex(ValueError, 'owned failure'):
                function()
        self.assertEqual(times.report()['operation_thread_cpu_work']['operation']['samples_total'], 1)
        self.assertEqual(times.cpu_turn, {})

    def test_attribution_retention_is_bounded_and_does_not_forget_worst_turn(self):
        times = soak.OperationTimes(limit=3, slow_limit=2, slow_ms=50)
        function = times.wrap('operation', lambda: None)
        for duration in (1000, 1, 50, 60, 55):
            times.begin('j')
            with mock.patch.object(soak.time, 'perf_counter', side_effect=(0, duration/1000)):
                function()
            times.finish(duration, focus='items', source='fixture-0')
        report = times.report()
        self.assertEqual(report['worst_key_turn']['milliseconds'], 1000)
        self.assertEqual([value['milliseconds'] for value in report['slow_key_turns']], [60,55])
        self.assertEqual(report['operation_work']['operation']['samples_retained'], 3)
        self.assertEqual(report['operation_work']['operation']['session_max_ms'], 1000)
        self.assertEqual(times.turn, {})
        self.assertIsNone(times.action)

    def test_idle_operations_are_not_attributed_to_a_following_key(self):
        times = soak.OperationTimes()
        function = times.wrap('operation', lambda: None)
        with mock.patch.object(soak.time, 'perf_counter', side_effect=(0, .5)):
            function()
        times.begin('j')
        times.finish(1, focus='items', source='fixture-0')
        self.assertEqual(times.report()['worst_key_turn']['operations'], {})
        self.assertEqual(times.report()['operation_work']['operation']['session_max_ms'], 500)

    def test_worst_turn_comparison_uses_unrounded_time(self):
        times = soak.OperationTimes()
        for duration, key in ((51.0004, 'a'), (51.0002, 'b')):
            times.begin(key)
            times.finish(duration, focus='items', source='fixture-0')
        self.assertEqual(times.report()['worst_key_turn']['generated_raw_key'], repr('a'))

    def test_post_run_verification_cannot_pollute_controller_attribution(self):
        times = soak.OperationTimes()
        function = times.wrap('operation', lambda: 42)
        times.begin('j')
        times.stop()
        with mock.patch.object(soak.time, 'perf_counter', side_effect=AssertionError('timer after stop')):
            self.assertEqual(function(), 42)
        self.assertEqual(times.report()['operation_work']['operation'], {'samples_total': 0})
        self.assertEqual(times.turn, {})
        self.assertIsNone(times.action)

    def test_invalid_workloads_cannot_create_fixtures(self):
        for options in ({'seconds':0}, {'seconds':float('nan')}, {'seconds':float('inf')},
                        {'seconds':7201}, {'records':99}, {'records':15001},
                        {'source_count':1}, {'source_count':41}, {'pace_ms':19}, {'pace_ms':1001}):
            with self.subTest(options=options), \
                 mock.patch.object(soak.tempfile, 'TemporaryDirectory', side_effect=AssertionError('fixture created')):
                with self.assertRaises(ValueError):
                    soak.run(**options)

    def test_rss_sampling_requires_an_explicit_boolean_before_any_fixture(self):
        for value in (None, 0, 1, 'yes'):
            with self.subTest(value=value), mock.patch.object(soak.tempfile, 'TemporaryDirectory',
                    side_effect=AssertionError('fixture created')), self.assertRaises(ValueError):
                soak.run(sample_rss=value)

    def test_non_temporary_output_cannot_create_fixtures(self):
        with mock.patch.object(soak.shutil, 'which', return_value='/usr/bin/sips'), \
             mock.patch.object(soak.tempfile, 'TemporaryDirectory', side_effect=AssertionError('fixture created')):
            with self.assertRaisesRegex(ValueError, 'temporary'):
                # The extracted review source itself lives in temp; choose an
                # explicitly non-temp path without ever attempting to write it.
                soak.run(output=Path('/signal-dash-not-written.json'))

    def test_large_reader_controls_are_finite_and_aggregate_bounded_before_fixtures(self):
        for options in ({'large_body_chars':True},{'large_body_chars':1},{'large_body_chars':1048577},
                        {'large_body_chars':float('nan')},{'large_body_chars':'65536'},
                        {'large_body_chars':1048576,'source_count':8}):
            with self.subTest(options=options), \
                 mock.patch.object(soak.tempfile,'TemporaryDirectory',side_effect=AssertionError('fixture created')):
                with self.assertRaises(ValueError):
                    soak.run(**options)

    def test_large_reader_fixture_has_deterministic_bounded_text_shapes(self):
        for size in (32768,65536):
            values=[soak.large_text(size,kind) for kind in range(3)]
            self.assertEqual([len(value) for value in values],[size]*3)
            self.assertEqual(values[1],'A'*size)
            self.assertTrue(values[2].startswith('<p>'))
            self.assertEqual(len(set(values)),3)

    def test_two_hour_limit_passes_validation_without_running_a_long_fixture(self):
        with mock.patch.object(soak.shutil, 'which', return_value='/usr/bin/sips'), \
             mock.patch.object(soak.tempfile, 'TemporaryDirectory', side_effect=RuntimeError('fixture gate')), \
             self.assertRaisesRegex(RuntimeError, 'fixture gate'):
            soak.run(seconds=7200)

    def test_fd_sampler_excludes_closed_enumeration_descriptor_and_nonnumeric_entries(self):
        entries = [Path('/dev/fd')/str(value) for value in (0,1,2,9,'other')]
        with mock.patch.object(Path, 'iterdir', return_value=iter(entries)), \
             mock.patch.object(soak.os, 'fstat', side_effect=(None,None,None,OSError('closed'))) as stat:
            self.assertEqual(soak.open_fds(),3)
        self.assertEqual(stat.call_args_list,[mock.call(value) for value in (0,1,2,9)])

    def test_unavailable_fd_inventory_is_not_reported_as_zero(self):
        with mock.patch.object(Path, 'iterdir', side_effect=OSError('unavailable')):
            self.assertIsNone(soak.open_fds())

    def test_rss_sampler_reads_only_its_own_pid_and_converts_ps_units(self):
        result = subprocess.CompletedProcess([],0,'123\n','')
        with mock.patch.object(soak.sys, 'platform', 'darwin'), \
             mock.patch.object(soak.subprocess, 'run', return_value=result) as execute:
            self.assertEqual(soak.process_rss(), 123*1024)
        execute.assert_called_once_with(['/bin/ps','-o','rss=','-p',str(os.getpid())],
            capture_output=True,text=True,timeout=2,check=True)

    def test_other_platforms_do_not_invent_rss_from_peak_counters(self):
        with mock.patch.object(soak.sys, 'platform', 'linux'), \
             mock.patch.object(soak.subprocess, 'run', side_effect=AssertionError('ps called')):
            self.assertIsNone(soak.process_rss())

    def test_cli_imports_core_modules_instead_of_same_named_benchmark_files(self):
        script = Path(soak.__file__)
        result = subprocess.run([sys.executable,str(script),'--help'],cwd=script.parent,
                                capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('--seconds',result.stdout)
        self.assertNotIn('Traceback',result.stdout+result.stderr)


@unittest.skipUnless(os.name=='posix' and shutil.which('sips'), 'requires owned POSIX helpers and macOS sips')
class SessionProbeIntegration(unittest.TestCase):
    def test_generated_local_media_is_admitted_while_remote_feed_media_stays_rejected(self):
        original = dashboard.cache_items
        admitted = []
        def cache(connection, identity, items, *args, **kwargs):
            if isinstance(items, list):
                for item in items:
                    if item.get('image'):
                        self.assertTrue(dashboard.item_images(item), 'owned local fixture was labeled as remote feed content')
                        self.assertEqual(dashboard.item_images({**item, '_kind': 'feed'}), [])
                        admitted.append(item['image'])
            return original(connection, identity, items, *args, **kwargs)
        with tempfile.TemporaryFile(mode='w+') as sink, \
             mock.patch.object(soak, 'process_rss', return_value=None), \
             mock.patch.object(dashboard, 'cache_items', cache), mock.patch.object(item_cache, 'cache_items', cache), \
             contextlib.redirect_stdout(sink):
            report = soak.run(seconds=2, records=100, source_count=2, pace_ms=20)
        self.assertGreaterEqual(len(admitted), 20)
        # This regression is about deterministic admission. Fast selection can
        # cancel all preparations within a two-second run; longer measured
        # mixed-media runs separately require completed image placements.
        self.assertTrue(report['workers_closed'])

    def test_sparse_large_body_run_exercises_pending_complete_and_owned_end_markers(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-large-soak-test-') as directory, \
             tempfile.TemporaryFile(mode='w+') as sink, \
             mock.patch.object(soak,'process_rss',return_value=None),contextlib.redirect_stdout(sink):
            report=soak.run(seconds=3,records=100,source_count=2,pace_ms=20,
                            large_body_chars=131072,output=Path(directory)/'report.json')
        self.assertTrue(report['workers_closed'])
        self.assertTrue(report['full_count_parity'])
        self.assertEqual(report['large_fixture_articles'],6)
        self.assertEqual(report['large_body_chars'],131072)
        for field in ('reader_jobs_started','reader_jobs_completed','reader_pending_draws','large_body_checks'):
            self.assertGreater(report['counters'][field],0,field)
        self.assertLessEqual(max(sample['reader_worker_pending'] for sample in report['samples']),2)

    def test_short_actual_controller_run_keeps_own_bodies_and_closes_workers(self):
        # OS RSS permission is independent of controller correctness.
        original_draw = dashboard.draw
        original_prepare=dashboard.prepare_cache_items
        preparation_policies=[]
        original_ui = dashboard.run_ui
        controller_checks = []
        def run_ui(*args, **kwargs):
            writes = kwargs.get('writes')
            self.assertIsNotNone(writes)
            self.assertIsNone(args[6], 'queued runtime installed a second checkpoint owner')
            self.assertEqual(args[2].execute('PRAGMA query_only').fetchone(), (1,))
            self.assertEqual(args[2].execute('PRAGMA busy_timeout').fetchone(), (0,))
            controller_checks.append(True)
            return original_ui(*args, **kwargs)
        def prepare(*args,**kwargs):
            preparation_policies.append(kwargs.get('cooperative',False))
            return original_prepare(*args,**kwargs)
        def verify_draw(*args, **kwargs):
            for function in (dashboard.time.time, dashboard.clear_terminal_graphics,
                             dashboard.set_terminal_mouse, dashboard.fetch_url,
                             soak.curses.curs_set, soak.curses.echo, soak.curses.noecho):
                self.assertNotIsInstance(function,mock.Mock,'recording stub polluted workload retention')
            return original_draw(*args, **kwargs)
        with tempfile.TemporaryDirectory(prefix='signal-dash-soak-test-') as directory, \
             tempfile.TemporaryFile(mode='w+') as sink, \
             mock.patch.object(soak, 'process_rss', side_effect=AssertionError('default OS RSS probe')), \
             mock.patch.object(dashboard, 'run_ui', run_ui), \
             mock.patch.object(dashboard, 'draw', verify_draw), \
             mock.patch.object(item_cache, 'prepare_cache_items', prepare), \
             contextlib.redirect_stdout(sink):
            output = Path(directory)/'report.json'
            report = soak.run(seconds=2, records=100, source_count=2, pace_ms=20, output=output, attribute=True)
            self.assertEqual(json.loads(output.read_text()),report)
        self.assertTrue(report['workers_closed'])
        self.assertEqual(controller_checks, [True])
        self.assertEqual(report['writer_mode'], 'leased queued')
        self.assertEqual(report['writer'], {'closed_cleanly': True, 'stopped': True,
            'connection_closed': True, 'pending': False, 'fatal': False})
        self.assertFalse(report['rss_sampling'])
        self.assertIsNone(report['reaped_children_cpu_seconds'])
        self.assertLessEqual(report['key_to_draw_work']['samples_total'], report['counters']['actions'])
        self.assertTrue(report['full_count_parity'])
        self.assertGreater(report['counters']['actions'],0)
        self.assertGreater(report['counters']['searches'],0)
        self.assertGreater(report['counters']['imports'],0)
        self.assertIn(True,preparation_policies,'generated source bypassed real worker preparation policy')
        self.assertGreater(report['counters']['own_body_checks'],0)
        self.assertIsNone(report['after_cleanup']['rss_bytes'])
        self.assertEqual(report['draw_work']['samples_total'],report['counters']['draws'])
        attribution = report['attribution']
        self.assertEqual(attribution['key_thread_cpu_work']['samples_total'],
                         report['key_to_draw_work']['samples_total'])
        self.assertEqual(attribution['operation_work']['draw']['samples_total'], report['counters']['draws'])
        self.assertEqual(attribution['operation_work'].keys(), attribution['operation_thread_cpu_work'].keys())
        for name, values in attribution['operation_work'].items():
            self.assertEqual(values['samples_total'], attribution['operation_thread_cpu_work'][name]['samples_total'])
        self.assertEqual(attribution['operation_work']['source_commit']['samples_total'], 0,
                         'writer-thread work was attributed to the UI')
        for name in ('page_keys', 'page_members', 'page_cost', 'selection_lookup'):
            self.assertIn(name, attribution['operation_work'])
        for name in ('snapshot_frame_enter','snapshot_wait','write_receipts','metadata_handoff'):
            self.assertIn(name,attribution['operation_work'])
        self.assertGreater(attribution['operation_work']['snapshot_frame_enter']['samples_total'],0)
        self.assertGreater(attribution['operation_work']['metadata_handoff']['samples_total'],0)
        self.assertGreater(attribution['operation_work']['reader_layout']['samples_total'], 0)
        self.assertIsNotNone(attribution['worst_key_turn'])
        self.assertGreaterEqual(attribution['worst_key_turn']['key_thread_cpu_ms'], 0)
        self.assertTrue(all('key_thread_cpu_ms' in turn for turn in attribution['slow_key_turns']))
        self.assertEqual(attribution['worst_key_turn']['operations'].keys(),
                         attribution['worst_key_turn']['operation_thread_cpu_ms'].keys())
        self.assertLessEqual(len(attribution['slow_key_turns']),32)


if __name__ == '__main__':
    unittest.main()
