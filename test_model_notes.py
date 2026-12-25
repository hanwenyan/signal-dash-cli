"""Official model/API note completeness, revision semantics and reader isolation."""
import contextlib
import curses
from datetime import date, timedelta
import html
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import item_cache
import dashboard
import feed_sources
import release_sources
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import not_modified, requests, response


def mistral_page():
    return b'''# Changelog

## 2026-10-06

- Released **FIRST_MODEL** (`first-id`). FIRST_OWN_END (model)
  - Capability and API alias details. NESTED_OWN_END
- Another same-day change. SAME_DAY_OWN_END (api)

## 2026-09-29

- SECOND_UPDATE SECOND_OWN_END (deprecated)

## 2025-12-09

- OLD_UPDATE OLD_OWN_END (other)
'''


def deepseek_page():
    return b'''<html><nav><h2>Not a date</h2>NAV_ONLY</nav><script>BAD_SCRIPT</script>
<div class="theme-doc-markdown markdown"><div class="row"><div class="col">
<h1>Change Log</h1><hr>
<h2 id="date-2026-09-10">Date: 2026-09-10<a class="hash-link">\xe2\x80\x8b</a></h2>
<h3 id="first-model">FIRST_MODEL<a class="hash-link">\xe2\x80\x8b</a></h3>
<p>FIRST_OWN_END <code>first-model</code> alias details.</p><b>API changes</b>
<ul><li>First capability<ul><li>NESTED_OWN_END</li></ul></li></ul>
<h3 id="second-model">SECOND_MODEL</h3><p>SECOND_OWN_END</p>
<table><tr><th>Capability</th><th>Change</th></tr><tr><td>Tools</td><td>New</td></tr></table>
<h2 id="date-2025-12-01">Date: 2025-12-01</h2>
<h3 id="old-model">OLD_MODEL</h3><p>OLD_OWN_END <a href="/never-fetch">Details</a></p>
<pre><code>literal(&quot;&lt;img src=&#x27;https://fixture.invalid/never-fetch&#x27;&gt;&quot;)</code></pre>
</div></div></div><footer>FOOTER_ONLY</footer></html>'''


FIXTURES = {'mistral-api': mistral_page, 'deepseek-api': deepseek_page}


def source(provider):
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id'] == provider)


class ModelNoteTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_sources_use_one_bounded_official_document_and_no_account_or_media(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider):
                row = source(provider)
                self.assertEqual((row['type'], row['provider'], row['group'], row['refresh_minutes']),
                                 ('index', provider, 'AI labs & APIs', '15'))
                self.assertEqual(row['url'], release_sources.RELEASE_URLS[provider])
                self.assertFalse({'token', 'cookie', 'api_key', 'account', '_sec_contact'} & row.keys())
                fetch = mock.Mock(return_value=fixture())
                with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media request')):
                    rows = dashboard.source_items(row, fetch)
                fetch.assert_called_once_with(row['url'])
                self.assertEqual(len(rows), 3)
                self.assertTrue(all(item['source'] == row['title'] for item in rows))

    def test_mistral_groups_all_bullets_in_one_publisher_day_without_borrowing_other_text(self):
        rows = feed_sources.parse_index('mistral-api', mistral_page())
        self.assertEqual([row['published'] for row in rows], ['2026-10-06', '2026-09-29', '2025-12-09'])
        for row, marker in zip(rows, ('FIRST_OWN_END', 'SECOND_OWN_END', 'OLD_OWN_END')):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(marker, text)
            for other in {'FIRST_OWN_END', 'SECOND_OWN_END', 'OLD_OWN_END'} - {marker}:
                self.assertNotIn(other, text)
            self.assertEqual(row['url'], 'https://docs.mistral.ai/resources/release-notes')
            self.assertEqual(row['_date_basis'], 'publisher date')
        self.assertIn('SAME_DAY_OWN_END', dashboard.html_to_text(rows[0]['body']))
        self.assertIn('NESTED_OWN_END', dashboard.html_to_text(rows[0]['body']))
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)

    def test_deepseek_same_day_cards_have_their_own_text_supplied_anchors_and_explicit_dates(self):
        rows = feed_sources.parse_index('deepseek-api', deepseek_page())
        self.assertEqual([row['published'] for row in rows], ['2026-09-10', '2026-09-10', '2025-12-01'])
        self.assertEqual([row['title'] for row in rows], ['FIRST_MODEL', 'SECOND_MODEL', 'OLD_MODEL'])
        for row, marker, anchor in zip(rows, ('FIRST_OWN_END', 'SECOND_OWN_END', 'OLD_OWN_END'),
                                       ('first-model', 'second-model', 'old-model')):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(marker, text)
            self.assertTrue(row['url'].endswith('#'+anchor))
            for other in {'FIRST_OWN_END', 'SECOND_OWN_END', 'OLD_OWN_END', 'NAV_ONLY', 'BAD_SCRIPT', 'FOOTER_ONLY'} - {marker}:
                self.assertNotIn(other, text)
        self.assertIn('API changes', dashboard.html_to_text(rows[0]['body']))
        self.assertIn('NESTED_OWN_END', dashboard.html_to_text(rows[0]['body']))
        self.assertIn('Capability | Change', dashboard.html_to_text(rows[1]['body']))
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)

    def test_insertions_reordering_and_edited_notes_have_explicit_content_revision_semantics(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider):
                old = feed_sources.parse_index(provider, fixture())
                edited = feed_sources.parse_index(provider, fixture().replace(b'FIRST_OWN_END', b'FIRST_REVISION_END'))
                self.assertNotEqual(old[0]['id'], edited[0]['id'])
                self.assertEqual([row['id'] for row in old[1:]], [row['id'] for row in edited[1:]])
                if provider == 'mistral-api':
                    added = fixture().replace(b'# Changelog', b'# Changelog\n\n## 2026-10-07\n\n- New NEW_OWN_END (api)')
                else:
                    added = fixture().replace(b'<h1>Change Log</h1>', b'<h1>Change Log</h1><h2>Date: 2026-09-11</h2>'
                                              b'<h3 id="new-model">NEW_MODEL</h3><p>NEW_OWN_END</p>')
                current = feed_sources.parse_index(provider, added)
                self.assertEqual([row['id'] for row in current[1:]], [row['id'] for row in old])
                if provider == 'mistral-api':
                    chunks = fixture().decode().split('## ')[1:]
                    reordered = ('# Changelog\n\n' + ''.join('## '+chunk for chunk in reversed(chunks))).encode()
                else:
                    payload = fixture()
                    start, middle, end = (payload.index(marker) for marker in
                        (b'<h3 id="first-model">', b'<h3 id="second-model">', b'<h2 id="date-2025-12-01">'))
                    reordered = payload[:start]+payload[middle:end]+payload[start:middle]+payload[end:]
                self.assertEqual({row['id'] for row in feed_sources.parse_index(provider, reordered)},
                                 {row['id'] for row in old})

    def test_complete_supported_collections_are_not_silently_sliced_at_index_limit(self):
        dates = [(date(2026, 10, 10)-timedelta(days=number)).isoformat() for number in range(120)]
        cases = {
            'mistral-api': ('# Changelog\n\n' + '\n\n'.join(f'## {day}\n\n- Note {number} OWN_END'
                           for number, day in enumerate(dates))).encode(),
            'deepseek-api': ('<div class="theme-doc-markdown"><h1>Change Log</h1>' + ''.join(
                f'<h2>Date: {day}</h2><h3 id="note-{number}">Note {number}</h3><p>OWN_END</p>'
                for number, day in enumerate(dates)) + '</div>').encode(),
        }
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            for provider, payload in cases.items():
                with self.subTest(provider=provider):
                    self.assertEqual(len(feed_sources.parse_index(provider, payload)), 120)

    def test_markdown_fenced_date_looking_lines_are_literal_not_new_updates(self):
        payload = mistral_page().replace(b'NESTED_OWN_END', b'NESTED_OWN_END\n\n```text\n## 2000-01-01\n- FAKE_CARD\n```')
        rows = feed_sources.parse_index('mistral-api', payload)
        self.assertEqual(len(rows), 3)
        self.assertIn('FAKE_CARD', dashboard.html_to_text(rows[0]['body']))
        self.assertEqual(rows[0]['published'], '2026-10-06')

    def test_missing_ambiguous_dates_headers_or_partial_sections_fail_with_no_partial_items(self):
        cases = (
            ('mistral-api', mistral_page().replace(b'# Changelog', b'# Unrelated')),
            ('mistral-api', mistral_page().replace(b'2026-10-06', b'October 6')),
            ('mistral-api', mistral_page().replace(b'2026-10-06', b'2026-02-30')),
            ('mistral-api', mistral_page().replace(b'2026-09-29', b'2026-10-06')),
            ('mistral-api', b'# Changelog\n\n## 2026-10-06'),
            ('mistral-api', mistral_page()+b'\n```text\nunfinished'),
            ('mistral-api', b'outside\n'+mistral_page()),
            ('deepseek-api', deepseek_page().replace(b'Change Log</h1>', b'Other page</h1>')),
            ('deepseek-api', deepseek_page().replace(b'Date: 2026-09-10', b'Date: September 10')),
            ('deepseek-api', deepseek_page().replace(b'Date: 2026-09-10', b'Date: 2026-02-30')),
            ('deepseek-api', deepseek_page().replace(b'id="second-model"', b'id="first-model"')),
            ('deepseek-api', deepseek_page().replace(b'id="second-model"', b'id="bad anchor"')),
            ('deepseek-api', b'<div class="theme-doc-markdown"><h1>Change Log</h1><h2>Date: 2026-09-10</h2></div>'),
            ('deepseek-api', b'<div class="theme-doc-markdown"><h1>Change Log</h1><h3 id="bad">No date</h3><p>x</p></div>'),
            ('deepseek-api', deepseek_page().replace(b'</div></div></div>', b'')),
            ('deepseek-api', deepseek_page().replace(b'<h2 id="date-2025-12-01">', b'<p><h2 id="date-2025-12-01">').replace(b'</h2>\n<h3 id="old-model">', b'</h2></p>\n<h3 id="old-model">')),
        )
        for provider, payload in cases:
            with self.subTest(provider=provider, size=len(payload)), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index(provider, payload)

    def test_duplicate_or_hidden_article_scopes_cannot_publish_a_partial_collection(self):
        for payload in (deepseek_page()+deepseek_page(), deepseek_page().replace(b'class="theme-doc-markdown markdown"',
                           b'class="theme-doc-markdown markdown" hidden')):
            with self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('deepseek-api', payload)

    def test_resources_encoding_and_complete_content_hash_before_excerpt_are_bounded(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider):
                with mock.patch.object(release_sources, 'MAX_DATED_NOTES', 2), self.assertRaisesRegex(ValueError, 'update count'):
                    feed_sources.parse_index(provider, fixture())
                with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 3), self.assertRaisesRegex(ValueError, '2 MiB'):
                    feed_sources.parse_index(provider, fixture())
                with self.assertRaisesRegex(ValueError, 'keeping cached content'):
                    feed_sources.parse_index(provider, fixture()+b'\xff')
                payload = fixture().replace(b'FIRST_OWN_END', b'FIRST_OWN_END '+b'words '*200+b'ORIGINAL_TAIL')
                with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
                    first = feed_sources.parse_index(provider, payload)[0]
                    edited = feed_sources.parse_index(provider, payload.replace(b'ORIGINAL_TAIL', b'UPDATED_TAIL'))[0]
                self.assertIn('excerpt shortened', dashboard.html_to_text(first['body']))
                self.assertNotEqual(first['id'], edited['id'])
        with self.assertRaisesRegex(ValueError, 'text size'):
            feed_sources.parse_index('mistral-api', b'# Changelog\n\n## 2026-10-06\n\n- '+b'x'*(1024*1024+1))

    def test_literal_media_and_terminal_controls_cannot_trigger_rendering_or_execution(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider):
                payload = fixture().replace(b'FIRST_OWN_END', b'FIRST_OWN_END\x1b[2J\x00')
                for row in feed_sources.parse_index(provider, payload):
                    self.assertNotIn('\x1b', row['body'])
                    self.assertNotIn('\x00', row['body'])
                    self.assertEqual(dashboard.item_images(row), [])
                    self.assertFalse({'image', 'video'} & row.keys())
                    self.assertEqual(dashboard.reader_tabs(row, 'post'), '[API UPDATE]')

    def test_supplied_body_and_flags_survive_repeated_imports_while_edits_become_unread(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                rows = feed_sources.parse_index(provider, fixture())
                dashboard.cache_items(connection, provider, rows, 30)
                item = dashboard.cached_items(connection, provider)[0]
                dashboard.set_item_flag(connection, provider, item, 'read', True)
                dashboard.set_item_flag(connection, provider, item, 'saved', True)
                hidden = dashboard.cached_items(connection, provider)[1]
                dashboard.set_item_flag(connection, provider, hidden, 'hidden', True)
                edited = feed_sources.parse_index(provider, fixture().replace(b'FIRST_OWN_END', b'FIRST_REVISION_END'))
                dashboard.cache_items(connection, provider, edited, 30)
                cached = dashboard.cached_items(connection, provider)
                original = next(item for item in cached if 'FIRST_OWN_END' in html.unescape(item['body']))
                fresh = next(item for item in cached if 'FIRST_REVISION_END' in html.unescape(item['body']))
                self.assertEqual((original['_read'], original['_saved']), ('1', '1'))
                self.assertEqual((fresh['_read'], fresh['_saved']), ('0', '0'))
                self.assertEqual(connection.execute('SELECT hidden FROM items WHERE source_id=? AND item_id=?',
                                 (provider, hidden['_item_id'])).fetchone(), (1,))
                for item in cached:
                    own = [value for value in ('FIRST_OWN_END', 'FIRST_REVISION_END', 'SECOND_OWN_END', 'OLD_OWN_END')
                           if value in html.unescape(item['body'])]
                    self.assertEqual(len(own), 1)

    def test_304_reuses_validators_without_parsing_or_extra_requests(self):
        for provider in FIXTURES:
            with self.subTest(provider=provider):
                row = source(provider)
                state = {'request_key': dashboard.source_request_key(row), 'etag': '"last-good"',
                         'content_at': str(time.time()), 'cache_available': '1'}
                with requests(not_modified(ETag='"last-good"')) as opener, \
                        mock.patch.object(release_sources, 'parse_notes', side_effect=AssertionError('304 parsed')):
                    update = dashboard.refresh_source(row, state)
                self.assertIsNone(update.items)
                self.assertEqual(opener.open.call_count, 1)
                self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"last-good"')

    def test_identical_complete_responses_skip_preparation_and_item_writes_without_validators(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                row = source(provider)
                with requests(response(fixture(), url=row['url'])):
                    first = dashboard.refresh_source(row)
                self.assertTrue(first.feed_digest)
                dashboard.cache_items(connection, provider, first.items, 30, http_state=first)
                dashboard.load_source_state(connection, row)
                state = {key: row.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
                original = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                with requests(response(fixture(), url=row['url'])), \
                        mock.patch.object(item_cache, 'prepare_cache_items', side_effect=AssertionError('duplicate prepared')):
                    second = dashboard.refresh_prepared_source(row, state)
                self.assertIsNone(second.items)
                dashboard.record_source_unchanged(connection, provider, second)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), original)

    def test_forced_changed_or_incomplete_cache_cannot_reuse_identical_snapshot(self):
        for provider, fixture in FIXTURES.items():
            row = source(provider)
            with requests(response(fixture(), url=row['url'])):
                first = dashboard.refresh_source(row)
            state = {'request_key': dashboard.source_request_key(row), 'feed_digest': first.feed_digest,
                     'cache_available': '1', 'date_available': '1', 'content_at': str(time.time())}
            for updated, force in ((state, True), ({**state, 'cache_available':'0'}, False),
                                   ({**state, 'date_available':'0'}, False)):
                with self.subTest(provider=provider, force=force, state=updated), requests(response(fixture(), url=row['url'])):
                    self.assertIsNotNone(dashboard.refresh_source(row, updated, force).items)
            with requests(response(fixture().replace(b'FIRST_OWN_END', b'EDITED_END'), url=row['url'])):
                edited = dashboard.refresh_source(row, state)
            self.assertIsNotNone(edited.items)
            self.assertNotEqual(edited.feed_digest, first.feed_digest)

    def test_failed_refresh_preserves_item_flags_and_last_good_validators(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                row = source(provider)
                with requests(response(fixture(), url=row['url'], ETag='"one"')):
                    first = dashboard.refresh_source(row)
                dashboard.cache_items(connection, provider, first.items, 30, http_state=first)
                original = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                with requests(response(b'<html>Challenge</html>', url=row['url'], ETag='"bad"')), \
                        self.assertRaisesRegex(ValueError, 'keeping cached content'):
                    dashboard.refresh_source(row)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), original)
                self.assertEqual(connection.execute('SELECT etag FROM source_state').fetchone()[0], '"one"')

    def test_current_draw_keeps_selected_note_body_isolated_at_both_widths(self):
        for provider, fixture in FIXTURES.items():
            row = source(provider)
            rows = dashboard.source_items(row, lambda _: fixture())
            row['_items'] = row['_display_items'] = rows
            for width in (96, 180):
                with self.subTest(provider=provider, width=width):
                    window = GridWindow(width, 34)
                    with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), mock.patch.object(curses, 'ACS_VLINE', 0, create=True):
                        dashboard.draw(window, [row], 0, rows, 1, 0, 'Generated API notes', 'preview', 'post', None)
                    left = dashboard.pane_layout(width)[1]+2
                    text = '\n'.join(window.line(index)[left:] for index in range(window.height-2))
                    self.assertIn('[API UPDATE]', text)
                    self.assertIn('SECOND_OWN_END', text)
                    self.assertNotIn('FIRST_OWN_END', text)
                    self.assertNotIn('OLD_OWN_END', text)

    def test_real_pty_navigation_and_failed_refresh_keep_cached_notes_readable(self):
        for provider, fixture in FIXTURES.items():
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                config, cache = Path(directory)/'fixture.toml', Path(directory)/'fixture.sqlite3'
                config.write_text(f'[[sources]]\nid="{provider}"\ntitle="API fixture"\ntype="index"\nprovider="{provider}"\n')
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    dashboard.cache_items(connection, provider, feed_sources.parse_index(provider, fixture()))
                bootstrap = 'import dashboard\ndashboard.fetch_url=lambda *a,**k:b"<html>Challenge</html>"\ndashboard.main()\n'
                with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'API fixture')
                    terminal.select_source(provider)
                    terminal.read_until(b'FIRST_OWN_END')
                    terminal.write(b'\tj')
                    terminal.read_until(b'SECOND_OWN_END')
                    terminal.write(b'r')
                    terminal.read_until(b'keeping cached content')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
