"""Publisher-native Cohere release notes: completeness, isolation and revisions."""
import contextlib
import copy
from datetime import date, timedelta
from pathlib import Path
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_sources
import release_sources
from test_http_cache import not_modified, requests, response

PAGE = 'https://docs.cohere.com/v2/changelog/'
CONTENT = '{http://purl.org/rss/1.0/modules/content/}encoded'


def fixture(count=3):
    root = ET.Element('rss', version='2.0')
    channel = ET.SubElement(root, 'channel')
    ET.SubElement(channel, 'title').text = 'Cohere Release Notes'
    for index in range(count):
        day = date(2026, 10, 14) - timedelta(days=index)
        item = ET.SubElement(channel, 'item')
        for name, value in {
            'title': f'New model {index}', 'link': PAGE + f'model-{index}',
            'guid': PAGE + f'model-{index}', 'pubDate': day.strftime('%a, %d %b %Y 00:00:00 GMT'),
            'description': f'SUMMARY_ONLY_{index}',
            CONTENT: f'<p>OWN_{index}_END <code>model-{index}</code></p><h2>Availability</h2>'
                     f'<ul><li>DETAIL_{index}_END</li></ul>',
        }.items():
            ET.SubElement(item, name).text = value
    return ET.tostring(root, encoding='utf-8')


def source():
    return next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                if row['id'] == 'cohere-api')


class CohereNotesTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_complete_native_archive_has_own_bodies_dates_and_links(self):
        rows = feed_sources.parse_index('cohere-api', fixture())
        self.assertEqual([row['published'] for row in rows], ['2026-10-14', '2026-10-13', '2026-10-12'])
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)
        for index, row in enumerate(rows):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(f'OWN_{index}_END', text)
            self.assertIn(f'DETAIL_{index}_END', text)
            self.assertNotIn('SUMMARY_ONLY', text)
            for other in set(range(3)) - {index}:
                self.assertNotIn(f'OWN_{other}_END', text)
            self.assertEqual(row['url'], PAGE + f'model-{index}')
            self.assertEqual(row['_date_basis'], 'publisher date')
            self.assertEqual(dashboard.reader_tabs(row, 'post'), '[API UPDATE]')

    def test_shared_source_is_free_native_rss_and_fetches_only_once(self):
        row = source()
        self.assertEqual((row['type'], row['provider'], row['group'], row['refresh_minutes']),
                         ('index', 'cohere-api', 'AI labs & APIs', '15'))
        self.assertEqual(row['url'], 'https://docs.cohere.com/v2/changelog.rss')
        self.assertFalse({'token', 'cookie', 'api_key', 'account', '_sec_contact'} & row.keys())
        fetch = mock.Mock(return_value=fixture())
        with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media request')):
            rows = dashboard.source_items(row, fetch)
        fetch.assert_called_once_with(row['url'])
        self.assertTrue(all(item['source'] == row['title'] for item in rows))

    def test_the_supplied_archive_is_not_sliced_at_the_generic_index_limit(self):
        with mock.patch.object(feed_sources, 'MAX_INDEX_ITEMS', 1):
            rows = feed_sources.parse_index('cohere-api', fixture(153))
        self.assertEqual(len(rows), 153)
        self.assertIn('OWN_152_END', dashboard.html_to_text(rows[-1]['body']))

    def test_repeated_same_link_and_readable_content_use_newest_publisher_day(self):
        root = ET.fromstring(fixture(1))
        duplicate = copy.deepcopy(root.find('channel/item'))
        duplicate.find('pubDate').text = 'Tue, 13 Oct 2026 00:00:00 GMT'
        duplicate.find(CONTENT).text = duplicate.find(CONTENT).text.replace('<p>', '<p class="updated-markup">', 1)
        root.find('channel').append(duplicate)
        first = release_sources.parse_notes('cohere-api', ET.tostring(root))
        root.find('channel').remove(duplicate)
        root.find('channel').insert(0, duplicate)
        self.assertEqual(first, release_sources.parse_notes('cohere-api', ET.tostring(root)))
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]['published'], '2026-10-14')
        self.assertEqual(first[0]['id'], release_sources.parse_notes('cohere-api', fixture(1))[0]['id'])

    def test_a_guid_may_name_the_page_file_behind_the_link(self):
        root = ET.fromstring(fixture(1))
        guid = root.find('channel/item/guid')
        expected, link = release_sources.parse_notes('cohere-api', ET.tostring(root)), guid.text
        guid.text = link + '#pages/changelog/2026-10-14-model-0'
        self.assertEqual(release_sources.parse_notes('cohere-api', ET.tostring(root)), expected)
        for text in (link + '#pages/other/2026-10-14-model-0', link + '#pages/changelog/../x/y', link + '-other#pages/changelog/x'):
            guid.text = text
            with self.subTest(guid=text), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('cohere-api', ET.tostring(root))

    def test_conflicting_same_guid_is_not_silently_overwritten(self):
        for field in ('title', CONTENT):
            root = ET.fromstring(fixture(1))
            duplicate = copy.deepcopy(root.find('channel/item'))
            duplicate.find(field).text += ' DIFFERENT_CONTENT'
            root.find('channel').append(duplicate)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'conflicting.*keeping cached content'):
                release_sources.parse_notes('cohere-api', ET.tostring(root))

    def test_publisher_dates_not_title_slug_or_fetch_clock_determine_the_day(self):
        root = ET.fromstring(fixture(1))
        root.find('channel/item/title').text = 'Release in February 2030'
        row = release_sources.parse_notes('cohere-api', ET.tostring(root))[0]
        self.assertEqual(row['published'], '2026-10-14')
        root.find('channel/item/pubDate').text = 'Wed, 14 Oct 2026 23:30:00 -0700'
        self.assertEqual(release_sources.parse_notes('cohere-api', ET.tostring(root))[0]['published'], '2026-10-15')

    def test_wrong_structure_required_fields_and_dates_reject_the_whole_snapshot(self):
        payloads = [fixture()[:-8], b'<html>Sign in</html>', b'<rss><channel/></rss>',
                    fixture().replace(b'<channel>', b'<channel/><channel>', 1),
                    fixture().replace(b'<item>', b'<wrapper><item>', 1).replace(b'</item>', b'</item></wrapper>', 1)]
        for name in ('title', 'link', 'guid', 'pubDate', CONTENT):
            for change in ('missing', 'empty', 'duplicate', 'nested'):
                root = ET.fromstring(fixture())
                item = root.find('channel/item')
                node = item.find(name)
                if change == 'missing':
                    item.remove(node)
                elif change == 'empty':
                    node.text = '  '
                elif change == 'duplicate':
                    item.append(copy.deepcopy(node))
                else:
                    ET.SubElement(node, 'unexpected')
                payloads.append(ET.tostring(root))
        for day in ('invalid', 'Wed, 14 Oct 2026 00:00:00', 'Fri, 30 Feb 2026 00:00:00 GMT',
                    'Fri, 31 Dec 9999 23:30:00 -0700'):
            root = ET.fromstring(fixture())
            root.find('channel/item/pubDate').text = day
            payloads.append(ET.tostring(root))
        for index, payload in enumerate(payloads):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('cohere-api', payload)

    def test_foreign_ambiguous_and_unsafe_links_or_guids_are_rejected(self):
        for link in ('http://docs.cohere.com/v2/changelog/model',
                     'https://docs.cohere.com.evil.invalid/v2/changelog/model',
                     'https://user@docs.cohere.com/v2/changelog/model',
                     'https://docs.cohere.com:443/v2/changelog/model',
                     PAGE + '../models', PAGE + 'model?track=1', PAGE + 'model#anchor',
                     PAGE + 'bad%0aname', PAGE + 'bad\nname', PAGE + 'model/extra'):
            root = ET.fromstring(fixture())
            root.find('channel/item/link').text = link
            root.find('channel/item/guid').text = link
            with self.subTest(link=repr(link)), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                release_sources.parse_notes('cohere-api', ET.tostring(root))
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            release_sources.parse_notes('cohere-api', fixture().replace(b'<guid>', b'<guid>not-the-link', 1))

    def test_body_markup_is_inert_without_image_video_or_attribute_payloads(self):
        root = ET.fromstring(fixture(1))
        root.find('channel/item/' + CONTENT).text = (
            '<p fve-mdx-b64="IGNORED_ATTRIBUTE">OWN_0_END</p>'
            '<script>BAD_SCRIPT</script><img src="https://fixture.invalid/tracker">'
            '<video src="https://fixture.invalid/clip"></video>'
            '<pre><code>&lt;img src="literal"&gt;</code></pre>')
        row = release_sources.parse_notes('cohere-api', ET.tostring(root))[0]
        text = dashboard.html_to_text(row['body'])
        for unexpected in ('BAD_SCRIPT', 'IGNORED_ATTRIBUTE', 'tracker', '/clip'):
            self.assertNotIn(unexpected, text)
        self.assertIn('<img src="literal">', text)
        self.assertFalse(dashboard.item_images(row))
        self.assertFalse(row.get('video'))

    def test_limits_reject_complete_snapshots_instead_of_returning_a_prefix(self):
        with mock.patch.object(release_sources, 'MAX_DATED_NOTES', 2), \
                self.assertRaisesRegex(ValueError, 'supported update count.*keeping cached content'):
            release_sources.parse_notes('cohere-api', fixture())
        with mock.patch.object(release_sources, 'MAX_PAGE_BYTES', 10), \
                self.assertRaisesRegex(ValueError, '2 MiB limit.*keeping cached content'):
            release_sources.parse_notes('cohere-api', fixture())
        root = ET.fromstring(fixture(1))
        root.find('channel/item/' + CONTENT).text = '<p>' + 'x'*(1024*1024+1) + '</p>'
        with self.assertRaisesRegex(ValueError, 'supported text size.*keeping cached content'):
            release_sources.parse_notes('cohere-api', ET.tostring(root))

    def test_edits_beyond_excerpt_reopen_the_same_identity_preserving_save_hide(self):
        payload = fixture().replace(b'OWN_0_END', b'LONG_BODY '*100 + b'OLD_TAIL')
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
            old = release_sources.parse_notes('cohere-api', payload)
            changed = release_sources.parse_notes('cohere-api', payload.replace(b'OLD_TAIL', b'NEW_TAIL'))
        self.assertEqual(old[0]['body'], changed[0]['body'])
        self.assertNotEqual(old[0]['_note_digest'], changed[0]['_note_digest'])
        for saved, hidden in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(saved=saved, hidden=hidden), contextlib.closing(dashboard.open_cache(':memory:')) as cache:
                dashboard.cache_items(cache, 'cohere-api', old, 30)
                cached = dashboard.cached_items(cache, 'cohere-api')
                for row in cached:
                    dashboard.set_item_flag(cache, 'cohere-api', row, 'read', True)
                dashboard.set_item_flag(cache, 'cohere-api', cached[0], 'saved', saved)
                dashboard.set_item_flag(cache, 'cohere-api', cached[0], 'hidden', hidden)
                dashboard.cache_items(cache, 'cohere-api', changed, 30)
                flags = cache.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall()
                self.assertEqual([row[0] for row in flags], [dashboard.item_id('cohere-api', row) for row in old])
                self.assertEqual([row[1] for row in flags], [0, 1, 1])
                self.assertEqual(flags[0][2:], (int(saved), int(hidden)))
                cached[0]['_read'] = '0'
                self.assertIs(dashboard.set_item_flag(cache, 'cohere-api', cached[0], 'read', True), False)

    def test_identical_feed_and_http_304_reuse_the_committed_snapshot_without_item_writes(self):
        row = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            with requests(response(fixture(), url=row['url'], ETag='"cohere"')):
                first = dashboard.refresh_source(row)
            dashboard.commit_source_refresh(cache, row, first)
            for payload in (fixture(), b''):
                dashboard.load_source_state(cache, row)
                state = {key: row.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
                reply = response(payload, url=row['url'], ETag='"cohere"') if payload else not_modified(ETag='"cohere"')
                with requests(reply):
                    unchanged = dashboard.refresh_source(row, state)
                self.assertIsNone(unchanged.items)
                statements = []
                cache.set_trace_callback(statements.append)
                try:
                    dashboard.record_source_unchanged(cache, row['id'], unchanged)
                finally:
                    cache.set_trace_callback(None)
                self.assertFalse(any(sql.lstrip().upper().startswith(('INSERT INTO ITEMS ', 'UPDATE ITEMS ', 'DELETE FROM ITEMS '))
                                     for sql in statements))

    def test_malformed_refresh_retains_old_bodies_flags_and_committed_validators(self):
        row = source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            with requests(response(fixture(), url=row['url'], ETag='"good"')):
                first = dashboard.refresh_source(row)
            dashboard.commit_source_refresh(cache, row, first)
            item = dashboard.cached_items(cache, row['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(cache, row['id'], item, flag, True)
            before = cache.execute('SELECT * FROM items').fetchall()
            state = cache.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone()
            with requests(response(fixture().replace(b'00:00:00 GMT', b'BAD_DATE', 1), url=row['url'], ETag='"bad"')), \
                    mock.patch.object(dashboard, 'collection_due', return_value=True):
                report = dashboard.refresh_once(cache, [row], timeout_seconds=2)
            self.assertEqual((report['failed'], report['updated']), (1, 0))
            self.assertEqual(cache.execute('SELECT * FROM items').fetchall(), before)
            self.assertEqual(cache.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone(), state)
            dashboard.load_source_state(cache, row)
            self.assertEqual(dashboard.source_health_status(row), 'ERROR')
