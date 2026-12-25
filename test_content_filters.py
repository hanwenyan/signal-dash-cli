"""Balanced curation must fail open and agree in Python, SQL and rendered UI."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import content_filters
import dashboard
import financial_signals
from item_store import BodyStore
import queue_handoff
import queue_store
import source_groups
from test_dashboard import GridWindow, TerminalHarness, TODAY_FIXTURE_DAY
from test_refresh_budget import LimitedWorker


def post(title, **values):
    return {'title': title, 'url': 'https://fixture.invalid/' + title,
            'published': '2026-10-20T12:00:00Z', 'body': title + '_OWN_BODY_END', **values}


class HintRulesTests(unittest.TestCase):
    def setUp(self):
        self.connection = self.enterContext(closing(sqlite3.connect(':memory:')))
        self.statement = ('SELECT ' + content_filters.sql_reason('t.title', 't.categories', 't.finance')
                          + ' FROM (SELECT ? AS title, ? AS categories, ? AS finance) t')

    def check_parity(self, title, categories=(), finance=''):
        normalized = title.casefold()
        expected = content_filters.metadata_reason(normalized, set(categories), finance=finance)
        actual = self.connection.execute(self.statement, (normalized, json.dumps(categories),
            financial_signals.ARTICLE_VERSION + ':' + finance if finance else '')).fetchone()[0]
        self.assertEqual(actual, expected, (title, categories))
        return actual

    def test_each_negative_pattern_has_a_reason_and_native_sql_parity(self):
        for label, phrases in content_filters.HEADLINES:
            for phrase in phrases:
                title = phrase.replace('*', 'Example')
                with self.subTest(title=title):
                    reason = self.check_parity(title)
                    self.assertIn(label, reason)
                    self.assertIn(phrase, reason)
        for category in content_filters.CATEGORIES:
            self.assertIn(category, self.check_parity('An announcement', [category]))

    def test_positive_evidence_overrides_promotion_with_word_boundaries(self):
        for term in content_filters.PROTECTED:
            for title in (f'Join us for {term}', f'{term}: how Example is building the future'):
                with self.subTest(title=title):
                    self.assertEqual(self.check_parity(title, ['events']), '')
        for title in ('Join us for quarterly results', 'Join us: Example raises $30M',
                      'Example opens a new office after an acquisition'):
            self.assertEqual(self.check_parity(title), '')
        self.assertTrue(self.check_parity('Join us for a modeling celebration'))
        for category in content_filters.PROTECTED_CATEGORIES:
            self.assertEqual(self.check_parity('Join us tomorrow', ['events', category]), '')

    def test_uncertain_metadata_is_visible_and_length_does_not_decide_quality(self):
        for title in ('New discovery', 'AI for utilities requires capability and control',
                      'How we built an automated reviewer', 'Short', 'A ' * 5000):
            self.assertEqual(self.check_parity(title), '')
        for categories in (['research'], ['company news'], ['story'], ['partner'], ['product launch']):
            self.assertEqual(self.check_parity('A useful announcement', categories), '')

    def test_unicode_quotes_controls_and_pattern_boundaries_cannot_change_sql(self):
        titles = ('JOIN US', 'join us', 'rejoin us', 'join user', "Join us '); DROP TABLE items; --",
                  'Join us\x00 model', 'Unrelated\x00 join us', 'Join us\nfor a webinar',
                  'Join us for cödé', 'Join us for code', 'İ: Join us', 'Join us for ßecurity')
        for prefix in ('', 'A ', '💡 ', 'é'):
            for title in titles:
                for categories in ((), ('events',), ('unknown',)):
                    with self.subTest(title=prefix + title, categories=categories):
                        self.check_parity(prefix + title, categories)

    def test_valid_financial_article_hint_protects_a_promotional_headline(self):
        item = post('Join us tomorrow', url='https://cohere.com/blog/example')
        item['_finance_article'] = json.dumps({'version': financial_signals.ARTICLE_VERSION,
            'url': item['url'], 'title': financial_signals.article_identity(item), 'label': 'funding'})
        self.assertEqual(content_filters.item_reason({'type': 'rss', 'curate': 'True'}, item), '')
        self.assertEqual(self.check_parity(item['title'], finance='funding'), '')
        item['title'] = 'Join us next week'  # A stale hint no longer protects a changed post.
        self.assertTrue(content_filters.item_reason({'type': 'rss', 'curate': 'True'}, item))

    def test_rules_are_opt_in_and_mail_local_or_custom_json_are_not_curated(self):
        item = post('Join us tomorrow')
        self.assertEqual(content_filters.item_reason({'type': 'rss'}, item), '')
        for kind in ('gmail', 'local', 'json', '', None, 'unknown', 'combined'):
            self.assertEqual(content_filters.item_reason({'type': kind, 'curate': 'True'}, item), '')
        for malformed in ('', 'not json', '{}', 'null', '42', '[null,42]'):
            self.assertTrue(content_filters.item_reason({'type': 'rss', 'curate': 'True'},
                            {**item, 'categories': malformed}))

    def test_sql_compiles_shared_rules_once_for_many_curated_sources(self):
        settings = tuple(queue_store.SourcePolicy(str(i), i, False, False, (), (), (), curate=True)
                         for i in range(40))
        expression, values = queue_store.filter_expression(settings)
        self.assertEqual(expression.count('AS noise LIMIT 1'), 1)
        self.assertEqual(values, tuple(str(i) for i in range(40)))


class CurationIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.connection = self.enterContext(closing(dashboard.open_cache(':memory:')))
        self.bodies = self.enterContext(closing(BodyStore(self.connection)))
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'news', 'title': 'News', 'type': 'rss', 'group': 'News', 'curate': 'True'},
            {'id': 'x', 'title': 'Expert X', 'type': 'rss', 'group': 'Workflows & ideas', 'paused': 'True', '_error': 'Old provider failure'},
            {'id': 'reddit', 'title': 'r/example', 'type': 'rss', 'group': 'Reddit', 'include_in_overview': 'False'},
        ]
        self.posts = [post('Join us tomorrow'), post('How Example is building a new business'),
                      post('How Example is building a compiler'), post('Uncertain useful post'),
                      post('Join us for financial results'), post('Join us next month')]
        dashboard.cache_items(self.connection, 'news', self.posts)
        dashboard.cache_items(self.connection, 'x', [post('Cached X')])
        dashboard.cache_items(self.connection, 'reddit', [post('Reddit own text')])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='x' OR json_extract(data,'$.title')='Join us tomorrow'")
            self.connection.execute("UPDATE items SET hidden=1 WHERE json_extract(data,'$.title')='Join us next month'")
        self.store = self.enterContext(closing(dashboard.make_queue_store(self.connection, self.sources, self.bodies)))

    def test_python_and_sql_views_counts_search_and_flags_agree(self):
        before = self.connection.execute('SELECT source_id,item_id,read,saved,hidden,data FROM items ORDER BY source_id,item_id').fetchall()
        for source in self.sources:
            source['_items'] = dashboard.cached_items(self.connection, source['id'])
            dashboard.apply_source_filters(source)
        for mode in (False, True, False):
            self.store.set_include_filtered(mode)
            for view in ('today', 'unread', 'saved', 'topic:reddit', 'topic:paused feeds'):
                python = dashboard.view_items(view, self.sources, include_filtered=mode)
                actual = list(self.store.rows(view=view))
                self.assertEqual([row['title'] for row in actual], [row['title'] for row in python], view)
            visible = list(self.store.rows(source_id='news'))
            self.assertIn('Join us tomorrow', [row['title'] for row in visible])  # Saved bypass.
            self.assertNotIn('Join us next month', [row['title'] for row in visible])  # Hidden does not.
            self.assertEqual('How Example is building a new business' in [row['title'] for row in visible], mode)
            self.assertTrue(all(dashboard.item_body(row).endswith('_OWN_BODY_END') for row in visible))
            self.assertEqual(self.store.counts(), self.store._count_values())
        after = self.connection.execute('SELECT source_id,item_id,read,saved,hidden,data FROM items ORDER BY source_id,item_id').fetchall()
        self.assertEqual(before, after)

    def test_explicit_filters_take_precedence_and_curation_is_frozen_in_worker_policy(self):
        self.sources[0]['exclude_title_terms'] = '["compiler"]'
        settings = queue_store.policies(self.sources, dashboard.filter_values)
        self.store.settings = settings
        self.store.invalidate()
        self.store.set_include_filtered(True)
        row = next(row for row in self.store.rows(source_id='news') if 'compiler' in row['title'])
        self.assertEqual(row['_filter_reason'], "Title contains 'compiler'")
        self.assertEqual(dashboard.filter_reason(self.sources[0], row), row['_filter_reason'])
        self.assertTrue(queue_handoff.Scope(settings, False, 0).settings[0].curate)
        with self.assertRaises(ValueError):
            queue_handoff.Scope((replace(settings[0], curate='True'),), False, 0)

    def test_rendered_collections_and_reason_fit_at_supported_widths(self):
        self.store.set_include_filtered(True)
        dashboard.add_combined_views(self.sources, self.store)
        sidebar = source_groups.Sidebar(self.sources)
        self.assertIn('Reddit', [row.label for row in sidebar.rows()])
        self.assertIn('Paused feeds', [row.label for row in sidebar.rows()])
        self.assertNotIn('Workflows & ideas', [row.label for row in sidebar.rows()])
        index = next(i for i, source in enumerate(self.sources) if source['id'] == 'news')
        rows = list(self.store.rows(source_id='news'))
        selected = next(i for i, row in enumerate(rows) if 'new business' in row['title'])
        for width in (96, 180):
            grid = GridWindow(width=width, height=40)
            with mock.patch.multiple(dashboard.curses, ACS_HLINE=ord('-'), ACS_VLINE=ord('|'), create=True):
                dashboard.draw(grid, self.sources, index, rows, selected, 0, 'All posts shown. f restores filters.',
                               'items', 'post', None, include_filtered=True, sidebar=sidebar)
            text = '\n'.join(grid.line(i) for i in range(grid.height))
            self.assertIn('Reddit', text)
            self.assertIn('Paused feeds', text)
            self.assertIn('ALL POSTS', text)
            self.assertIn('2 source warnings', text)  # A paused historical failure is not a live warning.
            self.assertTrue(all(len(grid.line(i)) == width for i in range(grid.height)))
        reason = dashboard.preview_lines(rows[selected], 60)
        self.assertIn('Likely customer promotion', '\n'.join(line for line, _ in reason))


class PausedSourceTests(unittest.TestCase):
    def test_schedule_manual_force_and_headless_collection_do_not_fetch_paused_sources(self):
        paused = {'id': 'x', 'title': 'X', 'type': 'rss', 'url': 'https://fixture.invalid/x',
                  'paused': 'True', '_needs_refresh': '1'}
        active = {'id': 'news', 'title': 'News', 'type': 'rss', 'url': 'https://fixture.invalid/news'}
        schedule, worker = dashboard.RefreshSchedule([paused, active], now=0), LimitedWorker()
        self.assertEqual(schedule.submit_due(worker, now=0), 1)
        self.assertEqual(worker.calls[0][0], ('refresh', 'news'))
        self.assertFalse(schedule.request(worker, 'x', force=True))
        schedule.queue_manual('x')
        schedule.finished('x', 'old failure', now=0)
        self.assertNotIn('x', schedule.manual)
        self.assertEqual(schedule.next_due['x'], float('inf'))
        self.assertEqual(dashboard.source_health_status(paused), 'PAUSED')
        self.assertFalse(dashboard.collection_due(paused, '', 100))
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('paused request')):
            with self.assertRaisesRegex(ValueError, 'paused'):
                dashboard.refresh_source(paused, force=True)
            with closing(dashboard.open_cache(':memory:')) as connection:
                before = connection.total_changes
                report = dashboard.refresh_once(connection, [paused])
                self.assertEqual((report['attempted'], report['excluded']), (0, 1))
                self.assertEqual(report['sources'][0]['reason'], 'paused')
                self.assertEqual(connection.total_changes, before)

    def test_defaults_pause_all_four_x_feeds_without_removing_sources(self):
        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        experts = [source for source in sources if source['id'] in {'boris-x', 'thariq-x', 'pete-x', 'mollick-x'}]
        self.assertEqual(len(experts), 4)
        self.assertTrue(all(source_groups.paused(source) for source in experts))
        self.assertTrue(all(source_groups.group_key(source) == 'paused feeds' for source in experts))
        self.assertTrue(all(not source_groups.overview_enabled(source) for source in experts))
        self.assertTrue(any(source['id'] == 'mollick' and not source_groups.paused(source) for source in sources))

    def test_config_requires_real_booleans_and_does_not_curate_mail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sources.toml'
            for field in ('paused', 'curate'):
                for value in ('"true"', '1', '[]'):
                    path.write_text('[[sources]]\nid="a"\ntype="rss"\nurl="https://fixture.invalid/feed"\n' + field + '=' + value)
                    with self.assertRaisesRegex(ValueError, field + '.*boolean'):
                        dashboard.load_sources(path)
            path.write_text('[[sources]]\nid="mail"\ntype="gmail"\ncurate=true')
            with self.assertRaisesRegex(ValueError, 'feed history'):
                dashboard.load_sources(path)


class CurationTerminalTests(unittest.TestCase):
    def test_real_f_key_reveals_reason_and_complete_own_post_body(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-curation-input-') as directory:
            config, cache = Path(directory) / 'sources.toml', Path(directory) / 'owned.sqlite3'
            config.write_text('[[sources]]\nid="news"\ntitle="Owned News"\ntype="rss"\n'
                              'url="https://fixture.invalid/feed"\ngroup="News"\ncurate=true\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'news', [
                    post('Normal post', body='NORMAL_POST_OWN_END', published=TODAY_FIXTURE_DAY),
                    post('Join us tomorrow', body='PROMOTION_POST_OWN_END', published=TODAY_FIXTURE_DAY)])
            bootstrap = ('import dashboard\n'
                         'dashboard.fetch_url=lambda *args,**kw: b"<rss><channel/></rss>"\n'
                         'dashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'NORMAL_POST_OWN_END')
                self.assertNotIn(b'Join us tomorrow', terminal.output)
                terminal.select_source('news')
                terminal.output.clear()
                terminal.write(b'f')
                terminal.read_until(b'All posts shown.')
                terminal.write(b'\tj')
                terminal.read_until(b'PROMOTION_POST_OWN_END')
                terminal.read_until(b'Likely event invitation')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)

    def test_real_r_key_keeps_paused_cache_readable_without_any_feed_request(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-paused-input-') as directory:
            config, cache = Path(directory) / 'sources.toml', Path(directory) / 'owned.sqlite3'
            config.write_text('[[sources]]\nid="expert"\ntitle="Owned Expert"\ntype="rss"\n'
                              'url="https://fixture.invalid/x"\ngroup="Workflows & ideas"\npaused=true\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'expert', [post('Old expert post', body='PAUSED_POST_OWN_END')])
            bootstrap = ('import dashboard\nrequests=[]\n'
                         'def fetch(*args,**kw):\n'
                         '    requests.append(1)\n'
                         '    raise AssertionError("paused request")\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n'
                         'print("PAUSED_REQUESTS="+str(len(requests)),flush=True)\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Paused feeds')
                terminal.select_source('expert')
                terminal.read_until(b'PAUSED_POST_OWN_END')
                terminal.write(b'r')
                terminal.read_until(b'Source paused: cached posts only.')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                terminal.read_until(b'PAUSED_REQUESTS=0')


if __name__ == '__main__':
    unittest.main()
