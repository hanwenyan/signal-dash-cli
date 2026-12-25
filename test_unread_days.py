"""Old unread posts are marked read by publication age; nothing else changes."""
import contextlib
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import cache_jobs
import dashboard
import test_ui_writes

DAY = 86400


def post(title, days=None, now=None):
    item = {'title': title, 'url': 'https://fixture.invalid/' + title, 'body': 'OWN_' + title}
    if days is not None:
        item['published'] = datetime.fromtimestamp((now or time.time()) - days * DAY, timezone.utc).isoformat()
    return item


class ExpiryTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def unread(self):
        return {title for title, in self.connection.execute(
            "SELECT json_extract(data,'$.title') FROM items WHERE read=0")}

    def refresh(self, items, **options):
        dashboard.cache_items(self.connection, 'feed', items, 30, **options)

    def test_publication_age_counts_even_when_the_feed_still_lists_the_post(self):
        self.refresh([post('new', 1), post('edge', 29.9), post('old', 30.1), post('undated')], unread_days=30)
        self.assertEqual(self.unread(), {'new', 'edge', 'undated'})
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 4)

    def test_saved_hidden_and_other_sources_are_untouched(self):
        self.refresh([post('saved', 90), post('hidden', 90), post('old', 90)])
        dashboard.cache_items(self.connection, 'other', [post('other', 90)], 30)
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE json_extract(data,'$.title')='saved'")
            self.connection.execute("UPDATE items SET hidden=1 WHERE json_extract(data,'$.title')='hidden'")
            self.assertEqual(dashboard.expire_unread(self.connection, 'feed', 30, time.time()), 1)
        self.assertEqual(self.unread(), {'saved', 'hidden', 'other'})

    def test_undated_post_ages_from_when_the_feed_last_listed_it(self):
        with mock.patch.object(dashboard.time, 'time', return_value=time.time() - 40 * DAY):
            self.refresh([post('undated')])
        with self.connection:
            self.assertEqual(dashboard.expire_unread(self.connection, 'feed', 30, time.time()), 1)

    def test_zero_keeps_unread_posts(self):
        self.refresh([post('old', 900)], unread_days=0)
        self.assertEqual(self.unread(), {'old'})

    def test_configuration_default_override_and_validation(self):
        def load(extra='', kind='rss'):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'c.toml'
                path.write_text(f'[[sources]]\nid="a"\ntype="{kind}"\nurl="https://fixture.invalid/a"\n{extra}\n')
                return dashboard.unread_day_limit(dashboard.load_sources(path)[0])
        self.assertEqual(load(), 30)
        self.assertEqual(load('unread_days=7'), 7)
        self.assertEqual(load('unread_days=0'), 0)
        self.assertEqual(load('retain_unread=true'), 0)
        self.assertEqual(load('retain_unread=true\nunread_days=90'), 90)
        self.assertEqual(load(kind='gmail'), 0)
        for value in ('true', '"30"', '-1', '3651', '1.5'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load('unread_days=' + value)
        with self.assertRaises(ValueError):
            load('unread_days=30', kind='gmail')
        self.assertEqual(dashboard.unread_day_limit({'type': 'rss'}), 0)  # --feed and imports.

    def test_launch_expires_paused_and_unchanged_sources_before_the_first_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'owned.sqlite3'
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                for identity in ('a', 'b'):
                    dashboard.cache_items(connection, identity, [post('new', 1), post('old' + identity, 60)], 30)
            sources = [{'id': identity, 'title': identity, 'type': 'rss', 'url': 'https://fixture.invalid/' + identity,
                        'unread_days': '30', 'paused': str(identity == 'b')} for identity in ('a', 'b')]
            with mock.patch.object(dashboard.curses, 'wrapper') as wrapper:
                dashboard.run_cached_ui(sources, path)
            self.assertIn('Marked 2 old unread posts read', wrapper.call_args.args[3])
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                self.assertEqual(connection.execute('SELECT SUM(read), COUNT(*) FROM items').fetchone(), (2, 4))


class QueuedRefreshTests(unittest.TestCase):
    """A refresh through the real writer also expires, and badges stay exact."""
    setUp = test_ui_writes.FrameTests.setUp
    events = test_ui_writes.FrameTests.events

    def test_refresh_expires_and_counts_match_a_full_recount(self):
        # The limit must survive the writer's frozen copy of the source.
        object.__setattr__(self.catalog.sources[0], 'unread_days', 30)
        update = dashboard.SourceRefresh(dashboard.prepare_cache_items('a', [post('new', 1), post('old', 60)]))
        self.assertTrue(self.writes.submit(cache_jobs.Refresh.freeze('a', update), user=False))
        self.assertTrue(self.events()[0].accepted)
        with self.writes.frame() as frame:
            self.assertTrue(frame.ready and frame.content)
            read = {row['title']: row['_read'] for row in self.store.rows(source_id='a')}
            self.assertEqual((read['new'], read['old']), ('0', '1'))
            self.assertEqual(self.store.counts(), self.store._count_values())

    def test_catalog_freezes_the_limit(self):
        self.sources[0]['unread_days'] = '7'
        catalog = cache_jobs.Catalog.freeze(self.sources, self.store.settings, dashboard.filter_values)
        self.assertEqual(dashboard.unread_day_limit(catalog.sources[0].mapping()), 7)


if __name__ == '__main__':
    unittest.main()
