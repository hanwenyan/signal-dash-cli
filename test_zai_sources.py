"""Offline advertised Markdown changelog regressions; no model/media downloads."""
import contextlib
import curses
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error

import dashboard
import feed_sources
import release_sources
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import headers, requests, response


def update(date='2026-10-09', title='FIRST_ZAI_UPDATE', body='FIRST_ZAI_BODY', extra=''):
    return f'<Update label="{date}" description="  {title}"{extra}>\n{body}\n</Update>\n'


def page(*updates):
    return ('> ## Documentation Index\n> INDEX_INSTRUCTIONS_ONLY\n\n# New Released\n'
            '> INTRO_ONLY\n\n## Models\n\n' + ''.join(updates) +
            '\nThis documentation is built and hosted by FOOTER_ONLY.').encode()


def fixture():
    return page(update(), update('2026-10-07', 'SECOND_ZAI_UPDATE', 'SECOND_ZAI_BODY'))


def source():
    return {'id': 'zai-api', 'title': 'Z.ai fixture', 'type': 'index', 'provider': 'zai-api',
            'url': release_sources.RELEASE_URLS['zai-api'], 'refresh_minutes': '15'}


class ZaiParserTests(unittest.TestCase):
    def test_own_title_date_body_and_verified_html_section_links(self):
        items = feed_sources.parse_index('zai-api', fixture())
        self.assertEqual([row['title'] for row in items], ['FIRST_ZAI_UPDATE', 'SECOND_ZAI_UPDATE'])
        self.assertEqual([row['published'] for row in items], ['2026-10-09', '2026-10-07'])
        self.assertEqual(items[0]['id'], 'zai-api:2026-10-09')
        self.assertEqual(items[0]['url'], 'https://docs.z.ai/release-notes/new-released#2026-10-09')
        self.assertEqual(items[0]['_date_basis'], 'publisher date')
        for index, marker in enumerate(('FIRST_ZAI_BODY', 'SECOND_ZAI_BODY')):
            text = dashboard.html_to_text(items[index]['body'])
            self.assertIn(marker, text)
            self.assertNotIn(('SECOND_ZAI_BODY', 'FIRST_ZAI_BODY')[index], text)
            for outside in ('INDEX_INSTRUCTIONS', 'INTRO_ONLY', 'FOOTER_ONLY'):
                self.assertNotIn(outside, text)

    def test_sorted_day_precision_is_not_a_fetch_or_modification_timestamp(self):
        items = release_sources.parse_notes('zai-api', page(
            update('2025-12-22', 'Older', 'OLD_BODY'), update('2026-08-26', 'Newer', 'NEW_BODY')))
        self.assertEqual([row['published'] for row in items], ['2026-08-26', '2025-12-22'])
        for date in ('', '2026-02-30', 'August 26', '2026-08-26T10:00:00Z', 'not-a-date'):
            with self.subTest(date=date), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('zai-api', page(update(date)))

    def test_backtick_and_tilde_fenced_wrapper_examples_stay_literal(self):
        for fence in ('```', '~~~~'):
            body = (f'OWN_BODY\n  {fence}text\n' + update('2000-01-01', 'EXAMPLE_NOT_AN_ITEM', 'EXAMPLE_BODY')
                    + f'  {fence}\nAFTER_EXAMPLE_BODY')
            with self.subTest(fence=fence):
                items = release_sources.parse_notes('zai-api', page(update(body=body)))
                self.assertEqual(len(items), 1)
                text = dashboard.html_to_text(items[0]['body'])
                self.assertIn('EXAMPLE_NOT_AN_ITEM', text)
                self.assertIn('AFTER_EXAMPLE_BODY', text)
                self.assertEqual(items[0]['published'], '2026-10-09')

    def test_fences_require_the_same_character_and_at_least_opening_length(self):
        body = '````text\n```\n~~~\n' + update('2000-01-01', 'LITERAL_EXAMPLE') + '````\nOWN_TAIL'
        items = release_sources.parse_notes('zai-api', page(update(body=body)))
        self.assertEqual(len(items), 1)
        self.assertIn('OWN_TAIL', dashboard.html_to_text(items[0]['body']))
        for body in ('```text\nnever closed', '~~~text\n```'):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('zai-api', page(update(body=body)))

    def test_markup_links_and_controls_cannot_become_media_or_terminal_commands(self):
        body = ('<img src="https://fixture.invalid/tracker">\n<script>NEVER_EXECUTE()</script>\n'
                '![Poster](https://fixture.invalid/poster.png)\n[Docs](/guides/fixture)\nOWN\x1b\x9b_BODY')
        item = release_sources.parse_notes('zai-api', page(update(title='TITLE\x1b\x9b', body=body)))[0]
        self.assertEqual(item['title'], 'TITLE')
        self.assertEqual(dashboard.item_images(item), [])
        self.assertEqual(dashboard.html_images(item['body']), ())
        self.assertNotIn('\x1b', json.dumps(item, ensure_ascii=False))
        self.assertNotIn('\x9b', json.dumps(item, ensure_ascii=False))
        self.assertIn('<img src=', dashboard.html_to_text(item['body']))
        self.assertIn('OWN_BODY', dashboard.html_to_text(item['body']))

    def test_explicit_component_ids_support_distinct_updates_on_one_day(self):
        items = release_sources.parse_notes('zai-api', page(update(),
            update(title='Same day', body='OTHER_BODY', extra=' id="second-on-same-day"')))
        self.assertEqual(len(dashboard.deduplicate_items(items)), 2)
        self.assertTrue(items[1]['url'].endswith('#second-on-same-day'))
        with self.assertRaisesRegex(ValueError, 'duplicate section links'):
            release_sources.parse_notes('zai-api', page(update(), update(title='Duplicate date')))

    def test_invalid_or_duplicate_attributes_missing_title_and_unsafe_ids_fail(self):
        cases = [update(extra=' label="2026-10-08"'), update(extra=' onclick="bad()"'),
                 update(extra=' id="bad anchor"'), update(extra=' id="../private"'),
                 update(title=''), update(title='x' * 2001),
                 '<Update label="2026-10-09" description/>',
                 '<Update label="2026-10-09" description="x"/>',
                 '<Update label="2026-10-09" description="x"> trailing\nBODY\n</Update>',
                 '<Update label="2026-10-09" description="x"><Update>\nBODY\n</Update>']
        for candidate in cases:
            with self.subTest(candidate=candidate[:60]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('zai-api', page(candidate))

    def test_complete_recognized_page_and_collection_are_required(self):
        valid = fixture()
        cases = [valid.replace(b'# New Released', b'# Unrelated page'),
                 valid.replace(b'## Models', b'## Other section'),
                 valid.replace(b'## Models', b'## Models\n## Models'),
                 valid.replace(b'# New Released', b'# New Released\n# New Released'),
                 valid.replace(b'## Models', b'## Models\n## Other section'),
                 page(), b'<html>Login challenge</html>', b'{}', valid + b'\xff']
        for payload in cases:
            with self.subTest(payload=payload[:50]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('zai-api', payload)

    def test_incomplete_nested_empty_and_unmatched_updates_fail_without_partial_results(self):
        candidates = [update().replace('</Update>', ''), update(body=' \n\t'), '</Update>\n',
                      update(body=update('2026-10-08'))]
        for candidate in candidates:
            with self.subTest(candidate=candidate[:50]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('zai-api', page(update(), candidate))

    def test_byte_text_item_and_excerpt_bounds_and_validation_beyond_display_limit(self):
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 3), self.assertRaisesRegex(ValueError, '2 MiB'):
            release_sources.parse_notes('zai-api', fixture())
        with self.assertRaisesRegex(ValueError, 'supported text size'):
            release_sources.parse_notes('zai-api', page(update(body='x' * (1024 * 1024 + 1))))
        updates = [update(extra=f' id="entry-{index}"') for index in range(101)]
        self.assertEqual(len(release_sources.parse_notes('zai-api', page(*updates))), 101)
        updates[-1] = update(title='', extra=' id="last"')
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            release_sources.parse_notes('zai-api', page(*updates))
        with self.assertRaisesRegex(ValueError, 'supported update count'):
            release_sources.parse_notes('zai-api', page(*(update(extra=f' id="entry-{i}"') for i in range(201))))
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
            item = release_sources.parse_notes('zai-api', page(update(body='long content ' * 100)))[0]
            self.assertIn('excerpt shortened', dashboard.html_to_text(item['body']))


class ZaiIntegrationTests(unittest.TestCase):
    def test_default_uses_one_bounded_metadata_request_and_no_accounts_or_other_links(self):
        configured = next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                          if row['id'] == 'zai-api')
        self.assertEqual(configured['url'], release_sources.RELEASE_URLS['zai-api'])
        self.assertEqual(dashboard.refresh_interval(configured), 900)
        with mock.patch.object(dashboard, 'fetch_url', return_value=fixture()) as fetch, \
             mock.patch.object(dashboard, 'load_gmail') as gmail:
            items = dashboard.source_items(configured)
        fetch.assert_called_once_with(configured['url'], max_bytes=2 * 1024 * 1024)
        gmail.assert_not_called()
        self.assertTrue(all(row['source'] == configured['title'] for row in items))
        self.assertTrue(all(dashboard.reader_tabs(row, 'post') == '[API UPDATE]' for row in items))

    def test_same_anchors_preserve_save_and_hide_but_reopen_changed_content(self):
        original = feed_sources.parse_index('zai-api', fixture())
        revised = feed_sources.parse_index('zai-api', fixture().replace(b'FIRST_ZAI_UPDATE', b'CORRECTED_TITLE')
                                           .replace(b'FIRST_ZAI_BODY', b'CORRECTED_BODY'))
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, 'zai-api', original, retain_days=30)
            first = dashboard.cached_items(connection, 'zai-api')[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, 'zai-api', first, flag, True)
            dashboard.cache_items(connection, 'zai-api', revised, retain_days=30)
            self.assertEqual(dashboard.item_id('zai-api', original[0]), dashboard.item_id('zai-api', revised[0]))
            stored = connection.execute('SELECT data, read, saved, hidden FROM items WHERE item_id=?',
                                        (first['_item_id'],)).fetchone()
            self.assertEqual(stored[1:], (0, 1, 1))
            self.assertIn('CORRECTED_BODY', stored[0])
            self.assertNotIn('SECOND_ZAI_BODY', stored[0])
            self.assertEqual(len(dashboard.cached_items(connection, 'zai-api')), 1)

    def test_304_skips_markdown_parsing_and_preserves_stored_text_and_flags(self):
        current = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(fixture(), url=current['url'], ETag='"unchanged"')):
                first = dashboard.refresh_source(current)
            dashboard.cache_items(connection, current['id'], first.items, retain_days=30, http_state=first)
            first_row = dashboard.cached_items(connection, current['id'])[0]
            for flag in ('read', 'saved'):
                dashboard.set_item_flag(connection, current['id'], first_row, flag, True)
            before = connection.execute('SELECT * FROM items').fetchall()
            dashboard.load_source_state(connection, current)
            state = {field: current.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
            unchanged = urllib.error.HTTPError(current['url'], 304, 'Not Modified', headers(), io.BytesIO())
            with requests(unchanged), mock.patch.object(release_sources, '_zai_markdown') as parse:
                refreshed = dashboard.refresh_source(current, state)
            self.assertIsNone(refreshed.items)
            parse.assert_not_called()
            dashboard.record_source_unchanged(connection, current['id'], refreshed)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)

    def test_changed_schema_preserves_committed_cache_and_http_state(self):
        current = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(fixture(), url=current['url'], ETag='"good"')):
                refreshed = dashboard.refresh_source(current)
            dashboard.cache_items(connection, current['id'], refreshed.items, retain_days=30, http_state=refreshed)
            first = dashboard.cached_items(connection, current['id'])[0]
            dashboard.set_item_flag(connection, current['id'], first, 'saved', True)
            before = connection.execute('SELECT * FROM items').fetchall()
            state = connection.execute('SELECT * FROM source_state').fetchall()
            with requests(response(b'# Wrong collection', url=current['url'], ETag='"bad"')), \
                 self.assertRaisesRegex(ValueError, 'keeping cached content'):
                dashboard.refresh_source(current)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(connection.execute('SELECT * FROM source_state').fetchall(), state)

    def test_draw_clears_previous_body_and_keeps_bottom_keyboard_actions_at_two_widths(self):
        items = dashboard.source_items(source(), mock.Mock(return_value=fixture()))
        current = {**source(), '_items': items}
        for width in (96, 180):
            layout = dashboard.ReaderLayout()
            layout.render(items[0], [], 'post', 70)
            window = GridWindow(width, 34)
            with self.subTest(width=width), mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(window, [current], 0, items, 1, 0, 'Fixture', 'preview', 'post', [],
                               reader_action=1, reader_layout=layout)
                text = '\n'.join(window.line(row) for row in range(window.height))
                self.assertIn('[API UPDATE]', window.line(0))
                self.assertIn('SECOND_ZAI_BODY', text)
                self.assertNotIn('FIRST_ZAI_BODY', text)
                self.assertIn('OPEN ORIGINAL', window.line(31))
                self.assertIn('COPY LINK', window.line(31))
            layout.clear()

    def test_real_curses_refresh_reader_and_failure_keep_saved_history_and_own_text(self):
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="zai-api"\ntitle="Zai fixture"\ntype="index"\nprovider="zai-api"\n')
            items = feed_sources.parse_index('zai-api', fixture().replace(b'FIRST_ZAI_UPDATE', b'OLD_ZAI_TITLE'))
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'zai-api', items, retain_days=30)
                first = dashboard.cached_items(connection, 'zai-api')[0]
                dashboard.set_item_flag(connection, 'zai-api', first, 'saved', True)
            bootstrap = ('import dashboard\ncalls=0\n'
                         'def fetch(*args, **kwargs):\n    global calls\n    calls+=1\n'
                         f'    return {fixture()!r} if calls == 1 else b"# Login challenge"\n'
                         'dashboard.fetch_url=fetch\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Zai fixture')
                terminal.select_source('zai-api')
                terminal.read_until(b'FIRST_ZAI_UPDATE')
                terminal.write(b'\tj')
                terminal.read_until(b'SECOND_ZAI_BODY')
                terminal.write(b'r')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                rows = dashboard.cached_items(connection, 'zai-api')
                self.assertEqual(len(rows), 2)
                first = next(row for row in rows if row['title'] == 'FIRST_ZAI_UPDATE')
                self.assertEqual(first['_saved'], '1')
                self.assertNotIn('SECOND_ZAI_BODY', first['body'])
                dashboard.load_source_state(connection, current := source())
                self.assertIn('keeping cached content', current['_error'])


if __name__ == '__main__':
    unittest.main()
