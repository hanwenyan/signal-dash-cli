"""Official daily RSS completeness, reader isolation and revision semantics."""
import contextlib
from datetime import date, timedelta
import html
from pathlib import Path
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_sources
import release_sources
from test_http_cache import requests, response

PAGE = 'https://platform.claude.com/docs/en/release-notes/overview'


def fixture(count=3):
    root = ET.Element('rss', version='2.0')
    channel = ET.SubElement(root, 'channel')
    ET.SubElement(channel, 'title').text = 'Claude Platform release notes'
    for index in range(count):
        day = date(2026, 10, 14) - timedelta(days=index)
        label = f'{day:%B} {day.day}, {day.year}'
        anchor = label.lower().replace(',', '').replace(' ', '-')
        item = ET.SubElement(channel, 'item')
        values = {'title': 'Claude Platform release notes — ' + label,
                  'link': PAGE + '#' + anchor, 'guid': PAGE + '#' + anchor,
                  'pubDate': day.strftime('%a, %d %b %Y 00:00:00 GMT'),
                  'description': f'<ul><li>MODEL_{index} OWN_{index}_END <code>model-id</code></li>'
                                 f'<li>ANOTHER_{index}_END <a href="https://fixture.invalid/docs">docs</a></li></ul>'}
        for key, value in values.items():
            ET.SubElement(item, key).text = value
    return ET.tostring(root, encoding='utf-8')


def source():
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id'] == 'claude-api')


class ClaudeNotesTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_shared_source_uses_one_public_native_feed_no_account_or_media(self):
        row = source()
        self.assertEqual((row['type'], row['provider'], row['group'], row['refresh_minutes']),
                         ('index', 'claude-api', 'AI labs & APIs', '15'))
        self.assertEqual(row['url'], release_sources.RELEASE_URLS['claude-api'])
        self.assertFalse({'token', 'cookie', 'api_key', 'account', '_sec_contact'} & row.keys())
        fetch = mock.Mock(return_value=fixture())
        with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media request')):
            rows = dashboard.source_items(row, fetch)
        fetch.assert_called_once_with(row['url'])
        self.assertTrue(all(item['source'] == row['title'] for item in rows))
        self.assertTrue(all(dashboard.reader_tabs(item, 'post') == '[API UPDATE]' for item in rows))

    def test_each_day_retains_all_own_bullets_actual_anchor_and_day_only_precision(self):
        rows = feed_sources.parse_index('claude-api', fixture())
        self.assertEqual([row['published'] for row in rows], ['2026-10-14', '2026-10-13', '2026-10-12'])
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)
        for index, row in enumerate(rows):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(f'OWN_{index}_END', text)
            self.assertIn(f'ANOTHER_{index}_END', text)
            for other in set(range(3)) - {index}:
                self.assertNotIn(f'OWN_{other}_END', text)
                self.assertNotIn(f'ANOTHER_{other}_END', text)
            self.assertEqual(row['url'], PAGE + f'#october-{14-index}-2026')
            self.assertEqual(row['_date_basis'], 'publisher date')

    def test_older_ordinal_day_titles_retain_the_exact_official_anchor(self):
        payload = fixture(1).replace(b'October 14,', b'October 14th,').replace(b'october-14-', b'october-14th-')
        row = release_sources.parse_notes('claude-api', payload)[0]
        self.assertEqual(row['published'], '2026-10-14')
        self.assertEqual(row['url'], PAGE + '#october-14th-2026')

    def test_archive_is_complete_above_the_generic_index_limit(self):
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            rows = feed_sources.parse_index('claude-api', fixture(153))
        self.assertEqual(len(rows), 153)
        self.assertIn('OWN_152_END', dashboard.html_to_text(rows[-1]['body']))

    def test_body_markup_is_inert_and_never_becomes_a_media_preview(self):
        payload = fixture(1).replace(b'OWN_0_END', html.escape(
            '<script>BAD_SCRIPT</script><img src="https://fixture.invalid/tracker">'
            '<pre><code>&lt;img src="literal"&gt;</code></pre> OWN_0_END').encode())
        row = release_sources.parse_notes('claude-api', payload)[0]
        text = dashboard.html_to_text(row['body'])
        self.assertNotIn('BAD_SCRIPT', text)
        self.assertNotIn('tracker', text)
        self.assertIn('<img src="literal">', text)
        self.assertIn('OWN_0_END', text)
        self.assertFalse(dashboard.item_images(row))
        self.assertFalse(row.get('video'))

    def test_partial_ambiguous_or_foreign_entries_reject_the_entire_snapshot(self):
        valid = fixture()
        cases = [valid[:-8], b'<html>Sign in</html>', valid.replace(b'<channel>', b'<channel/><channel>', 1),
                 valid.replace(b'<item>', b'<wrapper><item>', 1).replace(b'</item>', b'</item></wrapper>', 1),
                 valid.replace(b'<title>Claude Platform release notes', b'<title/> <title>Claude Platform release notes', 2),
                 valid.replace(b'<pubDate>', b'<pubDate/> <pubDate>', 1),
                 valid.replace(b'Wed, 14 Oct 2026', b'Wed, 14 Oct 2025', 1),
                 valid.replace(b'Wed, 14 Oct 2026', b'INVALID_DATE', 1),
                 valid.replace(b'00:00:00 GMT', b'00:00:00', 1),
                 valid.replace(b'October 14, 2026', b'February 30, 2026', 1),
                 valid.replace(b'#october-14-2026', b'#not-the-date', 1),
                 valid.replace(PAGE.encode(), b'https://foreign.invalid/overview', 1),
                 valid.replace(b'&lt;ul&gt;', b'&lt;script&gt;', 1),
                 valid.replace(b'<guid>', b'<missing-guid>', 1).replace(b'</guid>', b'</missing-guid>', 1),
                 b'<rss><channel/></rss>']
        root = ET.fromstring(valid)
        root.find('channel/item/description').text = '<img src="https://fixture.invalid/tracker">'
        cases.append(ET.tostring(root))
        for index, payload in enumerate(cases):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('claude-api', payload)

    def test_duplicate_entries_and_bounded_limits_never_return_partial_success(self):
        root = ET.fromstring(fixture(1))
        root.find('channel').append(ET.fromstring(ET.tostring(root.find('channel/item'))))
        with self.assertRaisesRegex(ValueError, 'duplicate section links.*keeping cached content'):
            release_sources.parse_notes('claude-api', ET.tostring(root))
        with mock.patch.object(release_sources, 'MAX_DATED_NOTES', 2), \
                self.assertRaisesRegex(ValueError, 'supported update count.*keeping cached content'):
            release_sources.parse_notes('claude-api', fixture())
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 10), \
                self.assertRaisesRegex(ValueError, '2 MiB limit.*keeping cached content'):
            release_sources.parse_notes('claude-api', fixture())
        with self.assertRaisesRegex(ValueError, 'supported text size.*keeping cached content'):
            release_sources.parse_notes('claude-api', fixture(1).replace(b'OWN_0_END', b'x'*(1024*1024+1)))

    def test_edited_day_becomes_unread_without_changing_identity_saved_or_hidden_state(self):
        old = release_sources.parse_notes('claude-api', fixture())
        changed = release_sources.parse_notes('claude-api', fixture().replace(b'OWN_0_END', b'NEW_MODEL_END'))
        for saved, hidden in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(saved=saved, hidden=hidden), contextlib.closing(dashboard.open_cache(':memory:')) as cache:
                dashboard.cache_items(cache, 'claude-api', old, 30)
                rows = dashboard.cached_items(cache, 'claude-api')
                for row in rows:
                    dashboard.set_item_flag(cache, 'claude-api', row, 'read', True)
                dashboard.set_item_flag(cache, 'claude-api', rows[0], 'saved', saved)
                dashboard.set_item_flag(cache, 'claude-api', rows[0], 'hidden', hidden)
                dashboard.cache_items(cache, 'claude-api', changed, 30)
                flags = cache.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall()
                self.assertEqual([row[0] for row in flags], [dashboard.item_id('claude-api', row) for row in old])
                self.assertEqual([row[1] for row in flags], [0, 1, 1])
                self.assertEqual(flags[0][2:], (int(saved), int(hidden)))

    def test_full_fingerprint_not_the_shortened_excerpt_controls_revisions(self):
        payload = fixture(1).replace(b'OWN_0_END', b'LONG_BODY '*100 + b'OLD_TAIL')
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
            old = release_sources.parse_notes('claude-api', payload)[0]
            changed = release_sources.parse_notes('claude-api', payload.replace(b'OLD_TAIL', b'NEW_TAIL'))[0]
        self.assertEqual(old['body'], changed['body'])
        self.assertEqual(dashboard.item_id('claude-api', old), dashboard.item_id('claude-api', changed))
        self.assertNotEqual(old['_note_digest'], changed['_note_digest'])

    def test_reordering_and_xml_formatting_do_not_change_note_fingerprints(self):
        root = ET.fromstring(fixture())
        channel = root.find('channel')
        for entry in reversed(channel.findall('item')):
            channel.remove(entry)
            channel.append(entry)
        ET.indent(root)
        before = release_sources.parse_notes('claude-api', fixture())
        self.assertEqual(before, release_sources.parse_notes('claude-api', ET.tostring(root)))

    def test_identical_validated_feed_reuses_snapshot_without_item_writes(self):
        row = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            with requests(response(fixture(), url=row['url'])):
                first = dashboard.refresh_source(row)
            dashboard.cache_items(cache, row['id'], first.items, 30, http_state=first)
            dashboard.load_source_state(cache, row)
            state = {key:row.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
            with requests(response(fixture(), url=row['url'])) as opener:
                second = dashboard.refresh_source(row, state)
            self.assertIsNone(second.items)
            self.assertEqual(second.feed_digest, first.feed_digest)
            self.assertEqual(opener.open.call_args.args[0].full_url, row['url'])
            statements = []
            cache.set_trace_callback(statements.append)
            dashboard.record_source_unchanged(cache, row['id'], second)
            cache.set_trace_callback(None)
            self.assertFalse(any(sql.lstrip().upper().startswith(('INSERT INTO ITEMS ', 'UPDATE ITEMS ', 'DELETE FROM ITEMS '))
                                 for sql in statements))


if __name__ == '__main__':
    unittest.main()
