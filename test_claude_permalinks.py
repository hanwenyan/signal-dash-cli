"""Publisher collision suffixes are dated links, not missing release notes."""
import contextlib
from pathlib import Path
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_sources
import release_sources
import test_claude_notes as fixtures
from test_http_cache import requests, response


def collision_feed(count=3, indexes=(0,)):
    root = ET.fromstring(fixtures.fixture(count))
    entries = root.find('channel').findall('item')
    for index in indexes:
        for field in ('link','guid'):
            entries[index].find(field).text += '-5'
    return ET.tostring(root,encoding='utf-8')


class ClaudePermalinkTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_named_section_uses_its_own_announcement_and_identity(self):
        payload = collision_feed(1).replace(b'#october-14-2026-5', b'#publisher-named-feature')
        row, = release_sources.parse_notes('claude-api', payload)
        self.assertEqual(row['id'], 'claude-api:publisher-named-feature')
        self.assertEqual(row['published'], '2026-10-14')
        self.assertIn('MODEL_0 OWN_0_END', row['title'])
        self.assertEqual(row['url'], fixtures.PAGE + '#publisher-named-feature')

    def test_a_section_named_with_one_word_is_accepted(self):
        payload = collision_feed(1).replace(b'#october-14-2026-5', b'#resumption')
        row, = release_sources.parse_notes('claude-api', payload)
        self.assertEqual((row['id'], row['url']), ('claude-api:resumption', fixtures.PAGE + '#resumption'))

    def test_numeric_collision_suffix_keeps_exact_publisher_link_id_day_and_own_body(self):
        original = release_sources.parse_notes('claude-api',fixtures.fixture())
        rows = feed_sources.parse_index('claude-api',collision_feed())
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[0]['url'],fixtures.PAGE+'#october-14-2026-5')
        self.assertEqual(rows[0]['id'],'claude-api:october-14-2026-5')
        self.assertEqual(rows[0]['published'],'2026-10-14')
        self.assertEqual(rows[0]['_note_digest'],original[0]['_note_digest'])
        self.assertEqual(rows[1:],original[1:],'existing unsuffixed notes must be unchanged')
        for index,row in enumerate(rows):
            text = dashboard.html_to_text(row['body'])
            self.assertIn(f'OWN_{index}_END',text)
            self.assertIn(f'ANOTHER_{index}_END',text)
            for other in set(range(3))-{index}:
                self.assertNotIn(f'OWN_{other}_END',text)
            self.assertFalse(dashboard.item_images(row))

    def test_ordinal_date_and_numeric_suffix_preserve_the_supplied_permalink(self):
        payload = collision_feed(1).replace(b'October 14,',b'October 14th,').replace(b'october-14-',b'october-14th-')
        row = release_sources.parse_notes('claude-api',payload)[0]
        self.assertEqual(row['url'],fixtures.PAGE+'#october-14th-2026-5')
        self.assertEqual(row['published'],'2026-10-14')

    def test_same_day_sections_remain_distinct_and_duplicate_links_still_fail(self):
        root = ET.fromstring(collision_feed(1))
        second = ET.fromstring(ET.tostring(root.find('channel/item')))
        for field in ('link','guid'):
            second.find(field).text = second.find(field).text.removesuffix('-5')+'-6'
        second.find('description').text = '<p>SECOND_SAME_DAY_OWN_END</p>'
        root.find('channel').append(second)
        payload = ET.tostring(root)
        rows = release_sources.parse_notes('claude-api',payload)
        self.assertEqual(len(dashboard.deduplicate_items(rows)),2)
        self.assertEqual(len({row['id'] for row in rows}),2)
        self.assertTrue(all(row['published']=='2026-10-14' for row in rows))
        self.assertIn('SECOND_SAME_DAY_OWN_END',dashboard.html_to_text(rows[1]['body']))
        self.assertNotIn('SECOND_SAME_DAY_OWN_END',dashboard.html_to_text(rows[0]['body']))
        root.find('channel').append(ET.fromstring(ET.tostring(second)))
        with self.assertRaisesRegex(ValueError,'duplicate section links.*keeping cached content'):
            release_sources.parse_notes('claude-api',ET.tostring(root))

    def test_suffix_support_never_accepts_wrong_days_hosts_queries_or_ambiguous_identifiers(self):
        payload = collision_feed()
        link = (fixtures.PAGE+'#october-14-2026-5').encode()
        invalid = [fixtures.PAGE+'#october-13-2026-5',fixtures.PAGE+'#october-14-2026-extra',
                   fixtures.PAGE+'#october-14-2026-0',fixtures.PAGE+'#october-14-2026-05',
                   fixtures.PAGE+'#october-14-2026--5',fixtures.PAGE+'#october-14-2026-5?x=1',
                   fixtures.PAGE+'#october-14-2026-%35',fixtures.PAGE+'#october-14-2026-5/other',
                   fixtures.PAGE+'#october-14-2026-'+('9'*300),fixtures.PAGE+'?x=1#october-14-2026-5',
                   'https://foreign.invalid/docs/en/release-notes/overview#october-14-2026-5',
                   'https://platform.claude.com.foreign.invalid/docs/en/release-notes/overview#october-14-2026-5']
        for replacement in invalid:
            with self.subTest(link=replacement),self.assertRaisesRegex(ValueError,'keeping cached content'):
                release_sources.parse_notes('claude-api',payload.replace(link,replacement.encode()))
        with self.assertRaisesRegex(ValueError,'keeping cached content'):
            release_sources.parse_notes('claude-api',payload.replace(link,link.removesuffix(b'-5')+b'-6',1))

    def test_collision_suffix_after_generic_output_limit_is_not_dropped(self):
        with mock.patch.object(feed_sources,'MAX_INDEX_ITEMS',1):
            rows = feed_sources.parse_index('claude-api',collision_feed(154,(0,153)))
        self.assertEqual(len(rows),154)
        self.assertTrue(rows[-1]['url'].endswith('-5'))
        self.assertIn('OWN_153_END',dashboard.html_to_text(rows[-1]['body']))

    def test_edited_suffixed_note_reopens_only_that_note_and_preserves_saved_hidden_state(self):
        original = release_sources.parse_notes('claude-api',collision_feed())
        edited = release_sources.parse_notes('claude-api',collision_feed().replace(b'OWN_0_END',b'NEW_MODEL_OWN_END'))
        self.assertEqual([row['id'] for row in original],[row['id'] for row in edited])
        for saved,hidden in ((False,False),(True,False),(False,True),(True,True)):
            with self.subTest(saved=saved,hidden=hidden),contextlib.closing(dashboard.open_cache(':memory:')) as cache:
                dashboard.cache_items(cache,'claude-api',original,30)
                hints = dashboard.cached_items(cache,'claude-api')
                for hint in hints:
                    dashboard.set_item_flag(cache,'claude-api',hint,'read',True)
                for flag,value in (('saved',saved),('hidden',hidden)):
                    dashboard.set_item_flag(cache,'claude-api',hints[0],flag,value)
                identity = hints[0]['_item_id']
                dashboard.cache_items(cache,'claude-api',edited,30)
                self.assertEqual(cache.execute('SELECT read,saved,hidden FROM items WHERE item_id=?',(identity,)).fetchone(),
                                 (0,int(saved),int(hidden)))
                self.assertEqual(cache.execute('SELECT SUM(read) FROM items').fetchone()[0],2)
                self.assertIs(dashboard.set_item_flag(cache,'claude-api',hints[0],'read',True),False)
                current = cache.execute('SELECT data FROM items WHERE item_id=?',(identity,)).fetchone()[0]
                self.assertIn('NEW_MODEL_OWN_END',current)

    def test_request_identity_reparses_only_claude_and_discards_old_http_validators(self):
        catalog = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        current = {row['id']:dashboard.source_request_key(row) for row in catalog}
        with mock.patch.dict(feed_sources.INDEX_ARCHIVE_VERSIONS,{'claude-api':'1'}):
            previous = {row['id']:dashboard.source_request_key(row) for row in catalog}
        self.assertEqual([identity for identity in current if current[identity]!=previous[identity]],['claude-api'])
        row = fixtures.source()
        state = {'request_key':previous[row['id']],'cache_available':'1','date_available':'1',
                 'etag':'"old-feed"','last_modified':'Wed, 14 Oct 2026 00:00:00 GMT',
                 'content_at':str(dashboard.time.time())}
        with requests(response(collision_feed(),url=row['url'],Content_Type='application/rss+xml')) as opener:
            update = dashboard.refresh_source(row,state)
        self.assertEqual(len(update.items),3)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url,row['url'])
        self.assertNotIn('if-none-match',{key.lower() for key,value in request.header_items()})
        self.assertNotIn('if-modified-since',{key.lower() for key,value in request.header_items()})
        self.assertEqual(opener.open.call_count,1)

    def test_one_bad_suffixed_entry_keeps_last_good_notes_flags_and_http_state(self):
        row = fixtures.source()
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache:
            notes = release_sources.parse_notes('claude-api',collision_feed())
            dashboard.cache_items(cache,row['id'],notes,30,dashboard.SourceRefresh(notes,etag='"last-good"'))
            hint = dashboard.cached_items(cache,row['id'])[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(cache,row['id'],hint,flag,True)
            before = (cache.execute('SELECT * FROM items ORDER BY item_id').fetchall(),cache.execute('SELECT * FROM source_state').fetchall())
            broken = collision_feed().replace(b'#october-14-2026-5',b'#october-14-2026-other')
            with requests(response(broken,url=row['url'],Content_Type='application/rss+xml')):
                with self.assertRaisesRegex(ValueError,'keeping cached content'):
                    update = dashboard.refresh_prepared_source(row)
                    dashboard.commit_source_refresh(cache,row,update)
            self.assertEqual((cache.execute('SELECT * FROM items ORDER BY item_id').fetchall(),cache.execute('SELECT * FROM source_state').fetchall()),before)


if __name__ == '__main__':
    unittest.main()
