"""Official export grammar, complete ingestion and versioned-note isolation."""
import contextlib
import curses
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


def markdown():
    return b'''# Changelog

> Documentation index instructions stay outside the cards.

## October, 2026

### Oct 8

Feature \xc2\xb7 Model: test-model \xc2\xb7 API: v1/responses

Released [FIRST_MODEL](https://fixture.invalid/model). FIRST_OWN_END

### Oct 8

Update \xc2\xb7 API: v1/responses

SECOND_UPDATE SECOND_OWN_END

### Oct 6

Fix

THIRD_UPDATE THIRD_OWN_END

```text
## January, 2000
### Jan 1
<img src="https://fixture.invalid/never-fetch">
```

## December, 2025

### Dec 9

Announcement

OLD_UPDATE OLD_OWN_END
'''


def source():
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id'] == 'openai-api')


class OpenAINoteTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_current_source_uses_one_public_export_without_credentials(self):
        row = source()
        self.assertEqual((row['type'], row['provider'], row['group'], row['refresh_minutes']),
                         ('index', 'openai-api', 'AI labs & APIs', '5'))
        self.assertEqual(row['url'], 'https://developers.openai.com/api/docs/changelog.md')
        for key in ('account', 'token', 'cookie', 'api_key', '_sec_contact'):
            self.assertNotIn(key, row)
        fetch = mock.Mock(return_value=markdown())
        with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media request')):
            items = dashboard.source_items(row, fetch)
        fetch.assert_called_once_with(row['url'])
        self.assertEqual(len(items), 4)
        self.assertTrue(all(item['source'] == row['title'] for item in items))

    def test_dates_and_text_are_card_local_and_same_day_updates_stay_separate(self):
        items = feed_sources.parse_index('openai-api', markdown())
        self.assertEqual([item['published'] for item in items], ['2026-10-08', '2026-10-08', '2026-10-06', '2025-12-09'])
        self.assertEqual([item['title'].split()[0] for item in items], ['Released', 'SECOND_UPDATE', 'THIRD_UPDATE', 'OLD_UPDATE'])
        for item, marker in zip(items, ('FIRST_OWN_END', 'SECOND_OWN_END', 'THIRD_OWN_END', 'OLD_OWN_END')):
            text = dashboard.html_to_text(item['body'])
            self.assertIn(marker, text)
            for other in {'FIRST_OWN_END', 'SECOND_OWN_END', 'THIRD_OWN_END', 'OLD_OWN_END'} - {marker}:
                self.assertNotIn(other, text)
            self.assertNotIn('Documentation index instructions', text)
            self.assertEqual(dashboard.html_images(item['body']), ())
            self.assertEqual(dashboard.reader_tabs(item, 'post'), '[API UPDATE]')
            self.assertEqual(item['url'], 'https://developers.openai.com/api/docs/changelog')
        self.assertEqual(len(dashboard.deduplicate_items(items)), 4)  # No invented anchors collapse same-day cards.
        self.assertIn('January, 2000', html.unescape(items[2]['body']))

    def test_all_supplied_updates_are_kept_instead_of_index_limit_truncation(self):
        payload = '# Changelog\n\n## October, 2026\n\n' + '\n\n'.join(
            f'### Oct 8\n\nFeature\n\nUnique model release {i}.' for i in range(125))
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            items = feed_sources.parse_index('openai-api', payload.encode())
        self.assertEqual(len(items), 125)
        self.assertIn('124', items[-1]['title'])

    def test_revision_ids_ignore_position_and_keep_unedited_notes_stable(self):
        old = feed_sources.parse_index('openai-api', markdown())
        added = markdown().replace(b'### Oct 8', b'### Oct 9\n\nFeature\n\nNEW_OWN_END\n\n### Oct 8', 1)
        updated = feed_sources.parse_index('openai-api', added)
        self.assertEqual([item['id'] for item in updated[1:]], [item['id'] for item in old])
        edited = feed_sources.parse_index('openai-api', markdown().replace(b'FIRST_OWN_END', b'FIRST_REVISION_END'))
        self.assertNotEqual(edited[0]['id'], old[0]['id'])
        self.assertEqual(edited[1:], old[1:])

    def test_edits_beyond_excerpt_limit_still_create_a_new_revision(self):
        payload = markdown().replace(b'FIRST_OWN_END', b'FIRST_OWN_END\n\n' + b'x' * 9000 + b' ORIGINAL_TAIL')
        old = feed_sources.parse_index('openai-api', payload)[0]
        new = feed_sources.parse_index('openai-api', payload.replace(b'ORIGINAL_TAIL', b'UPDATED_TAIL'))[0]
        self.assertEqual(old['body'], new['body'])
        self.assertNotEqual(old['id'], new['id'])

    def test_duplicate_revisions_reject_the_whole_export(self):
        payload = markdown().replace(b'### Oct 6', b'### Oct 8\n\nUpdate \xc2\xb7 API: v1/responses\n\nSECOND_UPDATE SECOND_OWN_END\n\n### Oct 6')
        with self.assertRaisesRegex(ValueError, 'duplicate update identities.*keeping cached content'):
            feed_sources.parse_index('openai-api', payload)

    def test_changed_notes_are_new_unread_revisions_without_mutating_saved_older_flags(self):
        row = source()
        old = dashboard.source_items(row, lambda _: markdown())
        revised = dashboard.source_items(row, lambda _: markdown().replace(b'FIRST_OWN_END', b'FIRST_REVISION_END'))
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, row['id'], old, retain_days=30)
            selected = dashboard.cached_items(connection, row['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, row['id'], selected, flag, True)
            before = connection.execute('SELECT data,read,saved,hidden FROM items WHERE source_id=? AND item_id=?',
                                        (row['id'], selected['_item_id'])).fetchone()
            dashboard.cache_items(connection, row['id'], revised, retain_days=30)
            self.assertEqual(connection.execute('SELECT data,read,saved,hidden FROM items WHERE source_id=? AND item_id=?',
                                               (row['id'], selected['_item_id'])).fetchone(), before)
            new = dashboard.cached_items(connection, row['id'])[0]
            self.assertIn('FIRST_REVISION_END', new['body'])
            self.assertEqual((new['_read'], new['_saved'], new['_hidden']), ('0', '0', '0'))
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 5)

    def test_invalid_or_partial_grammar_rejects_the_whole_snapshot(self):
        cases = [
            markdown().replace(b'# Changelog', b'# Login'),
            markdown().replace(b'## October, 2026', b'## October'),
            markdown().replace(b'### Oct 8', b'### Sep 8', 1),
            markdown().replace(b'### Oct 8', b'### Oct 32', 1),
            markdown().replace(b'### Oct 8', b'### Oct 8, 2026', 1),
            markdown().replace(b'Update \xc2\xb7 API: v1/responses', b'Unrecognized badge', 1),
            markdown().replace(b'SECOND_UPDATE SECOND_OWN_END', b'', 1),
            markdown() + b'\n## January, 2025\n',
            markdown() + b'\n### Dec 2\n\nFeature\n',
            markdown() + b'\n```text\nunfinished',
            markdown() + b'\n# Footer instructions\n',
            b'<html>Challenge page</html>',
            markdown() + b'\xff',
        ]
        for payload in cases:
            with self.subTest(payload=payload[-90:]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                feed_sources.parse_index('openai-api', payload)

    def test_payload_text_count_and_excerpts_are_bounded(self):
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 3), self.assertRaisesRegex(ValueError, '2 MiB'):
            release_sources.parse_notes('openai-api', markdown())
        with mock.patch.object(release_sources, 'MAX_OPENAI_NOTES', 3), self.assertRaisesRegex(ValueError, 'update count'):
            feed_sources.parse_index('openai-api', markdown())
        payload = markdown().replace(b'FIRST_OWN_END', b'x' * (1024*1024+1))
        with self.assertRaisesRegex(ValueError, 'text size'):
            release_sources.parse_notes('openai-api', payload)
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 20):
            item = feed_sources.parse_index('openai-api', markdown())[0]
        self.assertIn('excerpt shortened', item['body'])
        self.assertEqual(item['id'], feed_sources.parse_index('openai-api', markdown())[0]['id'])

    def test_controls_are_inert_text_and_revision_identity_is_independent_of_excerpt_size(self):
        payload = markdown().replace(b'SECOND_UPDATE', b'SECOND\x1b\x00_UPDATE')
        item = feed_sources.parse_index('openai-api', payload)[1]
        self.assertNotIn('\x1b', item['body'])
        self.assertNotIn('\x00', item['title'])
        self.assertEqual(dashboard.item_images(item), [])

    def test_validators_are_reused_without_parsing_or_following_links(self):
        row = source()
        state = {'request_key': dashboard.source_request_key(row), 'etag': '"last-good"',
                 'content_at': str(time.time()), 'cache_available': '1'}
        with requests(not_modified(ETag='"last-good"')) as opener, \
                mock.patch.object(release_sources, 'parse_notes', side_effect=AssertionError('304 parsed')):
            update = dashboard.refresh_source(row, state)
        self.assertIsNone(update.items)
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"last-good"')

    def test_identical_complete_export_skips_preparation_and_item_writes_without_http_validators(self):
        row = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(markdown(), url=row['url'])):
                first = dashboard.refresh_source(row)
            self.assertTrue(first.feed_digest)
            dashboard.cache_items(connection, row['id'], first.items, retain_days=30, http_state=first)
            dashboard.load_source_state(connection, row)
            state = {key: row.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with requests(response(markdown(), url=row['url'])), \
                    mock.patch.object(item_cache, 'prepare_cache_items', side_effect=AssertionError('duplicate prepared')):
                second = dashboard.refresh_prepared_source(row, state)
            self.assertIsNone(second.items)
            self.assertEqual(second.feed_digest, first.feed_digest)
            dashboard.record_source_unchanged(connection, row['id'], second)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            self.assertEqual(connection.execute('SELECT error FROM source_state').fetchone()[0], '')

    def test_changed_incomplete_missing_cache_and_forced_snapshots_cannot_use_identical_shortcut(self):
        row = source()
        with requests(response(markdown(), url=row['url'])):
            first = dashboard.refresh_source(row)
        state = {'request_key': dashboard.source_request_key(row), 'feed_digest': first.feed_digest,
                 'cache_available': '1', 'date_available': '1', 'content_at': str(time.time())}
        for updated, force in (({**state, 'cache_available':'0'}, False),
                               ({**state, 'date_available':'0'}, False), (state, True)):
            with self.subTest(state=updated, force=force), requests(response(markdown(), url=row['url'])):
                self.assertIsNotNone(dashboard.refresh_source(row, updated, force).items)
        with requests(response(markdown().replace(b'FIRST_OWN_END', b'FIRST_REVISION_END'), url=row['url'])):
            edited = dashboard.refresh_source(row, state)
        self.assertIsNotNone(edited.items)
        self.assertNotEqual(edited.feed_digest, first.feed_digest)
        with requests(response(b'# Changelog\n\n## October, 2026\n\n### Oct 8', url=row['url'])), \
                self.assertRaisesRegex(ValueError, 'keeping cached content'):
            dashboard.refresh_source(row, state)

    def test_failed_refresh_does_not_replace_content_flags_or_http_validators(self):
        row = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(markdown(), url=row['url'], ETag='"one"')):
                first = dashboard.refresh_source(row)
            dashboard.cache_items(connection, row['id'], first.items, retain_days=30, http_state=first)
            original = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with requests(response(b'# Changelog\n\n## October, 2026\n\n### Oct 8', url=row['url'], ETag='"bad"')), \
                    self.assertRaisesRegex(ValueError, 'keeping cached content'):
                dashboard.refresh_source(row)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), original)
            self.assertEqual(connection.execute('SELECT etag FROM source_state').fetchone()[0], '"one"')

    def test_generated_draw_preserves_own_body_at_both_widths(self):
        row = source()
        items = dashboard.source_items(row, lambda _: markdown())
        row['_items'] = row['_display_items'] = items
        for width in (96, 180):
            with self.subTest(width=width):
                window = GridWindow(width, 34)
                with mock.patch.object(curses, 'ACS_HLINE', 0, create=True), mock.patch.object(curses, 'ACS_VLINE', 0, create=True):
                    dashboard.draw(window, [row], 0, items, 1, 0, 'Fixture', 'preview', 'post', None)
                reader_left = dashboard.pane_layout(width)[1] + 2
                text = '\n'.join(window.line(i)[reader_left:] for i in range(window.height-2))
                self.assertIn('[API UPDATE]', text)
                self.assertIn('SECOND_OWN_END', text)
                self.assertNotIn('FIRST_OWN_END', text)
                self.assertNotIn('THIRD_OWN_END', text)

    def test_real_keyboard_mouse_and_failure_leave_cached_notes_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory)/'dashboard.toml', Path(directory)/'cache.sqlite3'
            config.write_text('[[sources]]\nid="openai-api"\ntitle="OpenAI API"\ntype="index"\nprovider="openai-api"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'openai-api', feed_sources.parse_index('openai-api', markdown()))
            bootstrap = 'import dashboard\ndashboard.fetch_url=lambda *a,**k:b"<html>Challenge</html>"\ndashboard.main()\n'
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OpenAI API')
                terminal.select_source('openai-api')
                terminal.read_until(b'FIRST_OWN_END')
                terminal.write(b'\t')
                terminal.write(b'j')
                terminal.read_until(b'SECOND_OWN_END')
                terminal.write(b'r')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
