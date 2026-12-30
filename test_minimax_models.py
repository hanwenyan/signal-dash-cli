"""Official model catalogue: own content, honest dates and bounded ingestion."""
import contextlib
import html
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import feed_sources
import release_sources
from item_store import BodyStore, item_body
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import requests, response

PROVIDER = 'minimax-models'
URL = 'https://platform.minimax.io/docs/release-notes/models.md'


def card(day='Jul. 31, 2026', title='FIRST_MODEL', body='FIRST_OWN_BODY_END',
         href='/docs/guides/fixture-model', **attributes):
    values = {'title': title, 'href': href, 'icon': 'file-text', 'cta': 'Learn More', **attributes}
    attrs = ' '.join(key + '="' + html.escape(value, quote=True) + '"' for key, value in values.items())
    return f'#### {day}\n\n<Card {attrs}>\n{body}\n</Card>\n'


def page(*cards):
    return ('> ## Documentation Index\n> INDEX_ONLY_NOT_CONTENT\n\n# Models\n\n'
            '> INTRO_ONLY_NOT_CONTENT\n\n' + '\n'.join(cards)).encode()


def fixture():
    return page(card(), card('Apr. 2026', 'MONTH_MODEL', 'MONTH_OWN_BODY_END'),
                card('Oct. 29, 2025', 'OLDER_MODEL', 'OLDER_OWN_BODY_END'))


def source():
    return {'id': PROVIDER, 'title': 'MiniMax fixture', 'type': 'index', 'provider': PROVIDER,
            'url': URL, 'refresh_minutes': '15', 'group': 'AI labs & APIs'}


class MiniMaxModelParserTests(unittest.TestCase):
    def parse(self, payload):
        return feed_sources.parse_index(PROVIDER, payload)

    def test_complete_cards_keep_own_titles_dates_links_and_excerpts(self):
        rows = self.parse(fixture())
        self.assertEqual([row['title'] for row in rows], ['FIRST_MODEL', 'MONTH_MODEL', 'OLDER_MODEL'])
        self.assertEqual([row['published'] for row in rows], ['2026-07-31', '', '2025-10-29'])
        for row, marker in zip(rows, ('FIRST_OWN_BODY_END', 'MONTH_OWN_BODY_END', 'OLDER_OWN_BODY_END')):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(marker, text)
            self.assertNotIn('INDEX_ONLY', text)
            self.assertNotIn('INTRO_ONLY', text)
            self.assertEqual(row['_kind'], 'release-note')
            self.assertEqual(row['_release_scope'], 'model')
            self.assertEqual(row['url'], 'https://platform.minimax.io/docs/guides/fixture-model')
            self.assertFalse(dashboard.item_images(row))
            self.assertNotIn('video', row)

    def test_cards_written_as_markdown_quotes_match_the_tagged_form(self):
        def quoted(day, title, body, href='https://platform.minimax.io/docs/guides/fixture-model.md'):
            return f'#### {day}\n\n> [card] [{title}]({href})\n>\n' + ''.join(f'> {line}\n' for line in body.split('\n'))
        rows = self.parse(page(quoted('Jul. 31, 2026', 'FIRST_MODEL', 'FIRST_OWN_BODY_END'),
                               quoted('Apr. 2026', 'MONTH_MODEL', 'MONTH_OWN_BODY_END'),
                               quoted('Oct. 29, 2025', 'OLDER_MODEL', 'OLDER_OWN_BODY_END')))
        self.assertEqual(rows, self.parse(fixture()))
        row, = self.parse(page(quoted('Jul. 31, 2026', 'A &amp; B\\_C', '**Bold** claim.\\\n\\\n&#x20;Next < line')))
        self.assertEqual(row['title'], 'A & B_C')
        self.assertIn('Bold claim.\n\nNext < line', html.unescape(row['body']))
        # Two cards under one day, without a blank line between them.
        both = self.parse(page(quoted('Jul. 31, 2026', 'ONE', 'FIRST') + quoted('X', 'TWO', 'SECOND').split('\n\n', 1)[1]))
        self.assertEqual([(row['title'], row['published']) for row in both], [('ONE', '2026-07-31'), ('TWO', '2026-07-31')])
        self.assertNotIn('SECOND', both[0]['body'])
        good = quoted('Jul. 31, 2026', 'ONE', 'FIRST')
        for broken in (good.replace('> FIRST\n', ''), good.replace('platform.minimax.io', 'evil.invalid'),
                       good.split('\n\n', 1)[1], good + '#### Aug. 2026\n', good + '> UNOWNED\n\n## Unknown\n'):
            with self.subTest(broken=broken[-60:]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                self.parse(page(broken))

    def test_month_only_dates_remain_undated_not_the_first_day_or_fetch_time(self):
        with mock.patch.object(dashboard.time, 'time', return_value=1792000000):
            row = self.parse(page(card('Apr. 2026')))[0]
        self.assertEqual((row['published'], row['_release_period'], row['_date_basis']), ('', '2026-04', 'publisher month'))
        self.assertIn('month only; day and time not supplied', row['body'])
        self.assertNotIn('2026-04-01', repr(row))
        self.assertIsNone(dashboard.timestamp_seconds(row['published']))

    def test_full_months_sept_and_calendar_boundaries_are_supported_without_a_clock(self):
        for label, day, period in (('September 2026', '', '2026-09'), ('Sept. 11, 2025', '2025-09-11', '2025-09'),
                                   ('Feb. 29, 2024', '2024-02-29', '2024-02'), ('December 31, 2025', '2025-12-31', '2025-12')):
            with self.subTest(label=label):
                row = self.parse(page(card(label)))[0]
                self.assertEqual((row['published'], row['_release_period']), (day, period))

    def test_invalid_dates_and_malformed_date_tails_fail_the_whole_catalogue(self):
        for label in ('', 'Undecember 2026', 'Apr. 32, 2026', 'Feb. 29, 2025', 'Jul. 31',
                      'Jul. 2026 time unknown', '2026-07-31', 'Jul. 31, 0000', 'Jul. 31, 10000'):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                self.parse(page(card(), card(label, 'INVALID_TAIL')))

    def test_shared_days_and_reused_document_links_are_separate_model_notices(self):
        href = '/docs/guides/fixture-model#shared-section'
        rows = self.parse(page(card(title='Model one', href=href), card(title='Model two', href=href),
                               card('Apr. 2026', 'Month release', href=href)))
        self.assertEqual(len({row['id'] for row in rows}), 3)
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)
        self.assertTrue(all(dashboard.story_url(row) == '' for row in rows))
        self.assertTrue(all(row['url'].endswith('#shared-section') for row in rows))

    def test_reordering_keeps_ids_and_publisher_order_not_invented_month_instants(self):
        first, second = card(), card('Apr. 2026', 'MONTH_MODEL', 'MONTH_BODY')
        before, after = self.parse(page(first, second)), self.parse(page(second, first))
        self.assertEqual([row['title'] for row in after], ['MONTH_MODEL', 'FIRST_MODEL'])
        self.assertEqual({row['title']: row['id'] for row in before}, {row['title']: row['id'] for row in after})

    def test_ids_hash_the_complete_excerpt_before_shortening(self):
        text = 'LONG_OWN_BODY ' * 1000
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 64):
            before = self.parse(page(card(body=text + 'OLD_TAIL')))[0]
            after = self.parse(page(card(body=text + 'NEW_TAIL')))[0]
        self.assertNotEqual(before['id'], after['id'])
        self.assertEqual(before['body'], after['body'])
        self.assertIn('Model excerpt shortened', before['body'])

    def test_title_and_link_edits_cannot_reuse_an_old_notice_identity(self):
        original = self.parse(page(card(title='A' * 190 + ' OLD')))[0]
        title_edit = self.parse(page(card(title='A' * 190 + ' NEW')))[0]
        link_edit = self.parse(page(card(title='A' * 190 + ' OLD', href='/docs/guides/other-model')))[0]
        self.assertEqual(original['title'], title_edit['title'])
        self.assertEqual(len({row['id'] for row in (original, title_edit, link_edit)}), 3)

    def test_fenced_card_and_date_examples_stay_in_their_own_excerpt(self):
        for fence in ('```', '~~~~'):
            body = ('OWN_BEFORE\n' + fence + 'md\n' + card('Apr. 2000', 'LITERAL_EXAMPLE', 'LITERAL_BODY')
                    + fence + '\nOWN_AFTER')
            with self.subTest(fence=fence):
                rows = self.parse(page(card(body=body)))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['published'], '2026-07-31')
                self.assertIn('LITERAL_EXAMPLE', dashboard.html_to_text(rows[0]['body']))
                self.assertIn('OWN_AFTER', dashboard.html_to_text(rows[0]['body']))

    def test_break_tags_and_entities_are_readable_without_executing_markup(self):
        row = self.parse(page(card(title='Model A & B', body='OWN_FIRST<br /><br />OWN_SECOND')))[0]
        self.assertEqual(row['title'], 'Model A & B')
        text = dashboard.html_to_text(row['body'])
        self.assertIn('OWN_FIRST\nOWN_SECOND', text)
        self.assertNotIn('<br', text)

    def test_incomplete_nested_missing_or_foreign_cards_are_not_partial_success(self):
        good = card()
        bad = (good.replace('</Card>', ''), good.replace('</Card>', '<Card title="Nested" href="/docs/guides/nested">'),
               good + '#### Aug. 2026\n', good.replace('</Card>', '</Card>FOREIGN_TAIL'),
               good.replace('FIRST_OWN_BODY_END', ''), good.replace('title="FIRST_MODEL"', 'title=""'),
               good.replace('title="FIRST_MODEL"', 'title="FIRST_MODEL" title="OTHER"'),
               good.replace('cta="Learn More"', 'onClick="runCode()"'), good.replace('>\nFIRST_OWN_BODY_END\n</Card>', '/>'),
               good.replace('FIRST_OWN_BODY_END', '```md\nUNCLOSED_EXAMPLE'))
        for broken in bad:
            with self.subTest(broken=broken[-90:]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                self.parse(page(card('Jan. 1, 2025', 'VALID_OLDER'), broken))

    def test_misplaced_wrappers_unknown_headings_and_duplicate_notices_fail(self):
        for payload in (b'<Card title="Outside" href="/docs/guides/a">BODY</Card>',
                        fixture().replace(b'# Models', b'# Different collection'),
                        fixture() + b'\n# Models\n', fixture() + b'\n## Unknown collection\n',
                        page(card(), card()), page()):
            with self.subTest(payload=payload[:70]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                self.parse(payload)

    def test_untrusted_links_controls_credentials_ports_traversal_and_mdx_are_rejected(self):
        good = 'https://platform.minimax.io/docs/guides/model'
        values = ('http://platform.minimax.io/docs/guides/model', 'https://evil.invalid/docs/guides/model',
                  'https://platform.minimax.io:443/docs/guides/model', 'https://@platform.minimax.io/docs/guides/model',
                  'https://user:pass@platform.minimax.io/docs/guides/model', '/docs/guides/../api-reference/model',
                  '/docs/guides/%2e%2e/model', good + '?token=secret', good + '#not/a/section',
                  'https://api.minimax.io/v1/model', '{execute_code()}', 'javascript:execute_code()', '\x1b' + good)
        for href in values:
            with self.subTest(href=href), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                self.parse(page(card(href=href)))
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            self.parse(page(card(title='\x1bBAD_TITLE')))

    def test_supported_publisher_paths_are_kept_without_fetching_destinations(self):
        for href in ('/docs/guides/model', 'https://platform.minimax.io/docs/api-reference/model',
                     'https://www.minimax.io/news/model', 'https://www.minimax.io/blog/model',
                     'https://www.minimax.io/models/text/model'):
            with self.subTest(href=href):
                row = self.parse(page(card(href=href)))[0]
                self.assertTrue(row['url'].startswith('https://'))
                self.assertFalse(dashboard.item_images(row))

    def test_size_count_and_encoding_limits_are_explicit_not_silent_slices(self):
        with mock.patch.object(release_sources, 'MAX_DATED_NOTES', 2):
            self.assertEqual(len(self.parse(page(card(title='One'), card(title='Two')))), 2)
            with self.assertRaisesRegex(ValueError, 'supported update count.*keeping cached content'):
                self.parse(page(card(title='One'), card(title='Two'), card(title='Three')))
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 2), self.assertRaisesRegex(ValueError, '2 MiB'):
            self.parse(fixture())
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            self.parse(b'\xff')


class MiniMaxModelIntegrationTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_one_metadata_request_no_articles_images_video_or_account(self):
        fetch = mock.Mock(return_value=fixture())
        rows = dashboard.source_items(source(), fetch)
        fetch.assert_called_once_with(URL)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row['source'] == 'MiniMax fixture' for row in rows))

    def test_new_source_binding_has_an_explicit_parser_version(self):
        original = dashboard.source_request_key(source())
        with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS, {PROVIDER: 'older'}):
            self.assertNotEqual(dashboard.source_request_key(source()), original)

    def test_independent_probe_inventory_ignores_fenced_examples(self):
        from benchmarks.model_notes import inventory, model_inventory
        payload = page(card(body='OWN_BODY\n```md\n' + card('Apr. 2000', 'LITERAL') + '```\nOWN_END'))
        rows, dates = model_inventory(payload)
        self.assertEqual(rows, [('FIRST_MODEL', 'https://platform.minimax.io/docs/guides/fixture-model')])
        self.assertEqual(dates, 1)
        self.assertEqual(inventory(PROVIDER, payload), (1, 1, []))

    def test_production_probe_reports_precise_and_month_dates_without_private_data(self):
        from benchmarks.model_notes import probe
        with requests(response(fixture(), url=URL), response(fixture(), url=URL)):
            result = probe(source(), True)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual((result['updates'], result['publisher_card_inventory'], result['month_only_updates']), (3, 3, 1))
        self.assertEqual((result['newest_publisher_day'], result['oldest_publisher_day']), ('2026-07-31', '2025-10-29'))
        self.assertEqual(result['unchanged_item_writes'], 0)
        self.assertNotIn('OWN_BODY', json.dumps(result))

    def test_default_topic_interval_and_private_source_omissions_remain_explicit(self):
        shared = {row['id']: row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        self.assertEqual(shared[PROVIDER]['group'], 'AI labs & APIs')
        self.assertEqual(dashboard.refresh_interval(shared[PROVIDER]), 900)
        self.assertEqual(shared[PROVIDER]['url'], URL)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'private.toml'
            path.write_text('[[sources]]\nid="only-local"\ntype="local"\ntitle="Local"\n')
            before = path.read_bytes()
            self.assertEqual([row['id'] for row in dashboard.load_sources(path)], ['only-local'])
            self.assertEqual(path.read_bytes(), before)

    def test_complete_cache_round_trip_month_precision_and_queue_identity(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, requests(response(fixture(), url=URL)):
            configured = source()
            first = dashboard.refresh_source(configured)
            dashboard.commit_source_refresh(connection, configured, first)
            dashboard.set_item_flag(connection, PROVIDER, first.items[0], 'saved', True)
            with contextlib.closing(BodyStore(connection)) as bodies, \
                    contextlib.closing(dashboard.make_queue_store(connection, [configured], bodies)) as store:
                rows = store.rows(source_id=PROVIDER)
                self.assertEqual(len(rows), 3)
                month = next(row for row in rows if row['title'] == 'MONTH_MODEL')
                self.assertEqual(month['_date_basis'], 'publisher month')
                self.assertEqual(month['_release_period'], '2026-04')
                self.assertEqual(month['_release_scope'], 'model')
                self.assertIn('MONTH_OWN_BODY_END', item_body(month))
                self.assertNotIn(month['_item_id'], {row['_item_id'] for row in store.rows(view='today')})
                self.assertIsNone(connection.execute("SELECT queue_time FROM items WHERE item_id=?", (month['_item_id'],)).fetchone()[0])

    def test_identical_full_response_skips_preparation_and_row_writes(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            configured = source()
            with requests(response(fixture(), url=URL)):
                first = dashboard.refresh_source(configured)
            dashboard.commit_source_refresh(connection, configured, first)
            dashboard.set_item_flag(connection, PROVIDER, first.items[0], 'saved', True)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            dashboard.load_source_state(connection, configured)
            state = {key: configured.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
            with requests(response(fixture(), url=URL)), \
                    mock.patch.object(dashboard, 'prepare_source_items', side_effect=AssertionError('unchanged rows prepared')):
                second = dashboard.refresh_prepared_source(configured, state)
            self.assertIsNone(second.items)
            changes = connection.total_changes
            self.assertFalse(dashboard.commit_source_refresh(connection, configured, second))
            self.assertEqual(connection.total_changes - changes, 1)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)

    def test_bad_tail_preserves_committed_cache_flags_and_good_http_state(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            configured = source()
            with requests(response(fixture(), url=URL, ETag='"good"')):
                first = dashboard.refresh_source(configured)
            dashboard.commit_source_refresh(connection, configured, first)
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, PROVIDER, first.items[0], flag, True)
            before = (connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),
                      connection.execute('SELECT * FROM source_state').fetchall())
            dashboard.load_source_state(connection, configured)
            state = {key: configured.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
            with requests(response(fixture() + b'\n#### Aug. 2026\n<Card title="Broken">', url=URL)), \
                    self.assertRaisesRegex(ValueError, 'keeping cached content'):
                dashboard.refresh_source(configured, state)
            self.assertEqual((connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(),
                              connection.execute('SELECT * FROM source_state').fetchall()), before)

    def test_model_copy_is_scoped_and_readable_at_both_terminal_widths(self):
        item = dashboard.source_items(source(), lambda _: fixture())[1]
        self.assertEqual(dashboard.reader_tabs(item, 'post'), '[MODEL UPDATE]')
        self.assertEqual(dashboard.reader_tabs({'_kind': 'release-note'}, 'post'), '[API UPDATE]')
        self.assertEqual(dashboard.reader_tabs({'_kind': 'model'}, 'post'), '[MODEL REPOSITORY]')
        for width in (96, 180):
            with self.subTest(width=width), mock.patch.multiple(dashboard.curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                window = GridWindow(width, 32)
                dashboard.draw(window, [source()], 0, [item], 0, 0, 'Generated model fixture', 'preview', 'post', [])
                text = '\n'.join(window.line(row) for row in range(32))
                self.assertIn('[MODEL UPDATE]', window.line(0))
                self.assertIn('MONTH_MODEL', text)
                preview = dashboard.pane_layout(width)[1] + 2
                reader = ' '.join(window.line(row)[preview:].strip() for row in range(2, 30))
                self.assertIn('month only', ' '.join(reader.split()))
                self.assertNotIn('2026-04-01', text)

    def test_health_does_not_promote_a_known_day_to_the_date_of_month_only_notices(self):
        configured = source()
        configured.update(_item_count='3', _newest_published='2026-07-31',
                          _newest_at=str(dashboard.timestamp_seconds('2026-07-31')))
        health = dashboard.source_health_item(configured, 1792022400)
        text = dashboard.html_to_text(health['body'])
        self.assertIn('Newest supplied release day', text)
        self.assertIn('month-only notices remain undated', text.casefold())
        self.assertLess(text.index('Month-only notices'), text.index('Items in last fetch'))
        self.assertNotIn('Newest published post', text)

    def test_curses_launch_save_source_failure_and_quit_preserve_the_notice(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root/'source.toml', root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="minimax-models"\ntype="index"\ntitle="MiniMax fixture"\n'
                              'provider="minimax-models"\ngroup="AI labs & APIs"\n')
            bootstrap = ('import dashboard\ncalls=0\ndef fetch(*args,**kwargs):\n'
                         '    global calls\n    calls+=1\n'
                         f'    return {fixture()!r} if calls==1 else b"<html>Changed format</html>"\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'MiniMax fixture')
                terminal.select_source(PROVIDER)
                terminal.read_until(b'[MODEL UPDATE]')
                terminal.write(b'\t\x1b[Cs')
                terminal.read_until(b'Saved.')
                terminal.write(b'r')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 3)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items WHERE saved=1').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
