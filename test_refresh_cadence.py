"""Six-hour configuration keeps manual refresh immediate and local media manual."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
from test_refresh_budget import LimitedWorker


class SixHourRefreshTests(unittest.TestCase):
    def source(self):
        return {'id': 'fixture', 'title': 'Fixture', 'type': 'rss',
                'url': 'https://example.org/feed', 'refresh_minutes': '360'}

    def test_source_configuration_supports_six_hours_for_every_remote_type(self):
        blocks = [
            'id="rss"\ntype="rss"\nurl="https://example.org/feed"',
            'id="index"\ntype="index"\nprovider="xai-news"',
            'id="hub"\ntype="huggingface"\nauthor="deepseek-ai"',
            'id="sec"\ntype="sec"\ncik="0001045810"',
            'id="mail"\ntype="gmail"\nquery="is:unread"',
        ]
        text = ''.join('[[sources]]\n' + block + '\nrefresh_minutes=360\n' for block in blocks)
        text += '[[sources]]\nid="local"\ntype="local"\n'
        with tempfile.TemporaryDirectory(prefix='six-hour-config-') as directory:
            path = Path(directory) / 'fixture.toml'
            path.write_text(text)
            sources = dashboard.load_sources(path)
        self.assertEqual({row['type'] for row in sources[:-1]}, dashboard.REMOTE_SOURCE_TYPES)
        self.assertTrue(all(dashboard.refresh_interval(row) == 21600 for row in sources[:-1]))
        schedule, worker = dashboard.RefreshSchedule(sources, now=0), LimitedWorker(8)
        self.assertEqual(schedule.submit_due(worker, now=0), 5)
        self.assertEqual({row[0][1] for row in worker.calls}, {'rss', 'index', 'hub', 'sec', 'mail'})
        self.assertTrue(all(not row[4] for row in worker.calls))
        self.assertEqual(schedule.next_due['local'], float('inf'))

    def test_successful_refresh_waits_the_full_six_hours_before_another(self):
        schedule, worker = dashboard.RefreshSchedule([self.source()], now=0), LimitedWorker()
        self.assertEqual(schedule.submit_due(worker, now=0), 1)
        worker.consume('fixture')
        schedule.finished('fixture', '', now=10)
        self.assertEqual(schedule.next_due['fixture'], 21610)
        self.assertEqual(schedule.submit_due(worker, now=21609.999), 0)
        self.assertEqual(schedule.submit_due(worker, now=21610), 1)

    def test_manual_force_bypasses_the_interval_then_restarts_it_after_success(self):
        schedule, worker = dashboard.RefreshSchedule([self.source()], now=0), LimitedWorker()
        schedule.next_due['fixture'] = 21600
        self.assertEqual(schedule.submit_due(worker, now=1), 0)
        with mock.patch.object(dashboard.refresh_schedule.time, 'monotonic', return_value=1):
            self.assertTrue(schedule.request(worker, 'fixture', force=True))
        self.assertTrue(worker.calls[-1][4])
        worker.consume('fixture')
        schedule.finished('fixture', '', now=2)
        self.assertEqual(schedule.next_due['fixture'], 21602)

    def test_failure_retry_is_separate_and_success_returns_to_six_hours(self):
        schedule = dashboard.RefreshSchedule([self.source()], now=0)
        schedule.finished('fixture', 'fixture timeout', now=1)
        self.assertEqual(schedule.next_due['fixture'], 61)
        schedule.finished('fixture', '', now=62)
        self.assertEqual(schedule.next_due['fixture'], 21662)
        self.assertNotIn('fixture', schedule.failures)

    def test_collection_due_respects_the_same_committed_six_hour_boundary(self):
        source = self.source()
        key = dashboard.source_request_key(source)
        source.update(_attempt_key=key, _checked_at='1000', _cache_available='1')
        self.assertFalse(dashboard.collection_due(source, key, 22599.999))
        self.assertTrue(dashboard.collection_due(source, key, 22600))

    def test_interactive_restart_reuses_committed_checked_time_and_backoff(self):
        candidate = self.source()
        key = dashboard.source_request_key(candidate)
        candidate.update(_attempt_key=key, _checked_at='1000', _cache_available='1', _needs_refresh='1')
        with mock.patch.object(dashboard.time, 'time', return_value=1300):
            schedule = dashboard.RefreshSchedule([candidate], now=10)
            self.assertEqual(schedule.next_due['fixture'], 21310)
            candidate.update(_error='Timed out', _failures='4')
            failed = dashboard.RefreshSchedule([candidate], now=10)
            self.assertEqual(failed.next_due['fixture'], 190)
            self.assertEqual(failed.failures['fixture'], 4)
            candidate['url'] += '/changed'
            self.assertEqual(dashboard.RefreshSchedule([candidate], now=10).next_due['fixture'], 10)


if __name__ == '__main__':
    unittest.main()
