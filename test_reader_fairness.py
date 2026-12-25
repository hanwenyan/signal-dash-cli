"""Reader CPU bursts must yield without changing content or cancellation."""
import gc
import threading
import time
import unittest
from unittest import mock
import weakref

import dashboard
import reader_work
from benchmarks import refresh_contention as probe


class ReaderFairnessTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_short_checkpoints_do_not_pause_per_line(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        with mock.patch.object(reader_work.time, 'monotonic', return_value=0), \
                mock.patch.object(reader_work.time, 'sleep') as pause:
            check = reader_work._ReaderCheck(job)
            for _ in range(100):
                check()
        pause.assert_not_called()

    def test_elapsed_bursts_pause_and_reset_their_deadline(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        quantum = reader_work._WORK_BURST_SECONDS
        clock = [0, quantum/2, quantum*1.1, quantum*1.2, quantum*1.5, quantum*2.3, quantum*2.4]
        with mock.patch.object(reader_work.time, 'monotonic', side_effect=clock), \
                mock.patch.object(reader_work.time, 'sleep') as pause:
            check = reader_work._ReaderCheck(job)
            for _ in range(4):
                check()
        self.assertEqual(pause.call_args_list, [mock.call(reader_work._WORK_PAUSE_SECONDS)]*2)

    def test_cancelled_job_raises_before_any_timer_or_pause(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        check = reader_work._ReaderCheck(job)
        job.cancelled.set()
        with mock.patch.object(reader_work.time, 'monotonic', side_effect=AssertionError('timer after cancel')), \
                mock.patch.object(reader_work.time, 'sleep') as pause:
            with self.assertRaises(reader_work.ReaderCancelled):
                check()
        pause.assert_not_called()

    def test_cancel_during_pause_is_checked_before_more_formatting(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        with mock.patch.object(reader_work.time, 'monotonic', side_effect=[0, 100]), \
                mock.patch.object(reader_work.time, 'sleep', side_effect=lambda _: job.cancelled.set()) as pause:
            check = reader_work._ReaderCheck(job)
            with self.assertRaises(reader_work.ReaderCancelled):
                check()
        pause.assert_called_once_with(reader_work._WORK_PAUSE_SECONDS)

    def test_preparation_uses_one_budget_for_extraction_and_wrapping(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        seen = []
        def extract(value, check):
            seen.append(check)
            self.assertEqual(value, job.body)
            return value
        def wrap(value, width, check):
            self.assertIs(check, seen[0])
            self.assertIsInstance(check, reader_work._ReaderCheck)
            return (('OWN_BODY', 0),)
        with mock.patch.object(reader_work, 'wrap_body', side_effect=wrap):
            result = reader_work.prepare(job, extract)
        self.assertEqual(result.lines, (('OWN_BODY', 0),))
        self.assertTrue(result.readable and result.reusable)

    def test_cancel_in_extraction_pause_never_publishes_partial_lines(self):
        job = reader_work.BodyJob(width=40, body='OWN_BODY')
        def extract(value, check):
            check()
            return 'MUST_NOT_PUBLISH'
        with mock.patch.object(reader_work.time, 'monotonic', side_effect=[0, 100]), \
                mock.patch.object(reader_work.time, 'sleep', side_effect=lambda _: job.cancelled.set()), \
                mock.patch.object(reader_work, 'wrap_body', side_effect=AssertionError('cancelled wrap')):
            self.assertIsNone(reader_work.prepare(job, extract))

    def test_synchronous_small_layouts_never_create_a_budget_or_pause(self):
        with mock.patch.object(reader_work.time, 'monotonic', side_effect=AssertionError('synchronous timer')), \
                mock.patch.object(reader_work.time, 'sleep', side_effect=AssertionError('synchronous pause')):
            self.assertEqual(reader_work.wrap_body('OWN_BODY', 40, lambda: None), (('OWN_BODY', 0), ('', 0)))

    def test_complete_output_matches_the_unyielding_reader_and_releases_its_job(self):
        body = '<p>OWN_START 日本語 &amp; words</p><p>' + 'alpha-beta--gamma words. '*2500 + '</p><p>OWN_END</p>'
        expected = reader_work.BodyOutcome(reader_work.wrap_body(dashboard.reader_body_text(body, lambda: None), 40, lambda: None))
        job = reader_work.BodyJob(width=40, body=body)
        reference = weakref.ref(job)
        actual = reader_work.prepare(job, dashboard.reader_body_text)
        self.assertEqual(actual, expected)
        del job
        gc.collect()
        self.assertIsNone(reference())

    def test_real_worker_pauses_off_main_thread_and_keeps_every_line(self):
        body = '<p>OWN_START</p><p>' + 'alpha-beta--gamma words. '*24000 + '</p><p>OWN_END</p>'
        job = reader_work.BodyJob(width=106, body=body)
        expected = reader_work.BodyOutcome(reader_work.wrap_body(dashboard.reader_body_text(body, lambda: None), 106, lambda: None))
        native_sleep = time.sleep
        main = threading.get_ident()
        pauses = []
        def pause(seconds):
            self.assertNotEqual(threading.get_ident(), main)
            pauses.append(seconds)
            native_sleep(seconds)
        worker = dashboard.BackgroundWorker()
        try:
            with mock.patch.object(time, 'sleep', side_effect=pause):
                worker.submit('reader-fairness', reader_work.prepare, job, dashboard.reader_body_text)
                results, deadline = [], time.monotonic()+5
                while not results and time.monotonic() < deadline:
                    results = worker.poll()
                    if not results:
                        native_sleep(.001)
                self.assertTrue(results, 'reader did not finish')
                self.assertEqual(results[0].error, '')
                self.assertEqual(results[0].value, expected)
            self.assertTrue(pauses)
            self.assertEqual(set(pauses), {reader_work._WORK_PAUSE_SECONDS})
        finally:
            job.cancelled.set()
            worker.close()
            for thread in worker.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())


class ReaderPressureProbeTests(unittest.TestCase):
    def test_fixed_work_cost_preserves_all_content_and_rejects_unbounded_inputs(self):
        from benchmarks.reader_cpu import preparation_cost
        reports = preparation_cost((32768,), 1)
        self.assertEqual(len(reports), 6)
        for kind in ('token', 'hyphens', 'paragraph'):
            cases = [row for row in reports if row['kind'] == kind]
            self.assertEqual({row['cooperative'] for row in cases}, {False, True})
            self.assertEqual(len({row['complete_sha256'] for row in cases}), 1)
        for sizes, count in (((), 1), ((1,), 1), ((True,), 1), ((32768,), 0), ((32768,), 6)):
            with self.subTest(sizes=sizes, count=count), self.assertRaises(ValueError):
                preparation_cost(sizes, count)

    def test_invalid_pressure_modes_are_rejected_before_creating_a_cache(self):
        for options in ({'reader_pressure': 'unknown'}, {'reader_pressure': 'token', 'busy': 3},
                        {'reader_pressure': 'hyphens', 'parse_pressure': True, 'cooperative': True}):
            with self.subTest(options=options), mock.patch.object(probe, 'measured_cache', side_effect=AssertionError('cache created')):
                with self.assertRaises(ValueError):
                    probe.probe(**options)

    def test_real_reader_pressure_preserves_cells_full_archive_flags_counts_and_cleanup(self):
        control = probe.probe(24, 3, 1)
        current = probe.probe(24, 3, 1, busy=1, cooperative=True, reader_pressure='hyphens')
        self.assertEqual(current['frames'], control['frames'])
        self.assertEqual(current['archive_sha256'], control['archive_sha256'])
        self.assertTrue(current['all_workers_closed'] and current['flags_unchanged'] and current['full_count_parity'])
        self.assertLessEqual(current['samples'][0]['page_queries'], 1)

    def test_rss_pressure_uses_complete_escaped_data_and_still_preserves_foreground_rows(self):
        data = [{'title': 'Own & title', 'url': 'https://fixture.invalid/a?x=1&y=2', 'body': '<p>OWN_BODY 日本語</p>'}]
        rows = dashboard.rss_sources.parse_feed(probe.rss_pressure_payload(data))
        for key in ('title', 'url', 'body'):
            self.assertEqual(rows[0][key], data[0][key])
        control = probe.probe(24, 3, 1)
        current = probe.probe(24, 3, 1, busy=1, cooperative=True, parse_pressure=True)
        self.assertEqual(current['frames'], control['frames'])
        self.assertEqual(current['archive_sha256'], control['archive_sha256'])
        self.assertTrue(current['all_workers_closed'] and current['flags_unchanged'] and current['full_count_parity'])


if __name__ == '__main__':
    unittest.main()
