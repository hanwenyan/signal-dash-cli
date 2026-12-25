"""Discussion metadata is optional, bounded and independent of story state."""
from contextlib import closing
import json
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_versions
import hn_metadata
import hn_recovery
import rss_sources
from test_hn_recovery import hit, payload


URL = 'https://hnrss.org/frontpage?points=150&count=10'
DISCUSSION = 'https://news.ycombinator.com/item?id=12345'
SOURCE = {'id': 'owned-hn-metadata', 'type': 'rss', 'title': 'HN', 'url': URL}


def footer(points='150', comments='25', url=DISCUSSION):
    return (f'<p>Comments URL: <a href="{url}">{url}</a></p>\n'
            f'<p>Points: {points}</p>\n<p># Comments: {comments}</p>\n')


def rss(body=None, *, creator='owned-submitter', discussion=DISCUSSION, guid=DISCUSSION):
    root = ET.Element('rss')
    entry = ET.SubElement(ET.SubElement(root, 'channel'), 'item')
    for name, value in (('title', 'Complete headline'), ('link', 'https://fixture.invalid/article'),
                        ('guid', guid), ('comments', discussion),
                        ('pubDate', 'Sun, 18 Oct 2026 01:00:00 GMT'),
                        ('description', body if body is not None else '<p>Original context.</p>\n' + footer()),
                        (rss_sources.CREATOR, creator)):
        if value is not None:
            ET.SubElement(entry, name).text = value
    return ET.tostring(root)


def parse(data, url=URL):
    return rss_sources.parse_feed(data, base_url=url)[0]


def metadata(item):
    return json.loads(item[hn_metadata.FIELD])


class HnMetadataTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_feed_carries_typed_snapshot_counts_link_and_submitter_without_changing_original_fields(self):
        data = rss()
        with mock.patch.object(hn_metadata, 'rss_fields', return_value={}):
            before = parse(data)
        after = parse(data)
        self.assertEqual(metadata(after), {'platform': 'hacker-news', 'item_id': '12345',
                                          'url': DISCUSSION, 'points': 150, 'comments': 25,
                                          'submitter': 'owned-submitter'})
        self.assertEqual({key: value for key, value in after.items() if key != hn_metadata.FIELD}, before)
        self.assertEqual(feed_versions.evidence(before), feed_versions.evidence(after))
        self.assertEqual(dashboard.item_id(SOURCE['id'], before), dashboard.item_id(SOURCE['id'], after))
        self.assertNotIn('article_author', metadata(after))

    def test_only_known_frontpage_origin_qualifies_not_matching_article_text(self):
        data = rss()
        for url in ('', 'http://hnrss.org/frontpage', 'https://hnrss.org:443/frontpage',
                    'https://user:secret@hnrss.org/frontpage', 'https://hnrss.org.evil.invalid/frontpage',
                    'https://fixture.invalid/feed', 'https://hnrss.org/newcomments',
                    'https://hnrss.org/frontpage#fragment', 'https://hnrss.org/\nfrontpage'):
            with self.subTest(url=url):
                self.assertNotIn(hn_metadata.FIELD, parse(data, url))
        self.assertEqual(metadata(parse(data, 'https://hnrss.org/frontpage?q=tools')), metadata(parse(data)))
        self.assertFalse(hn_metadata.frontpage('https://hnrss.org/frontpage?' + 'q' * 8192))

    def test_unrecognized_missing_and_conflicting_discussion_fields_abstain(self):
        for discussion, guid in ((None, DISCUSSION), (DISCUSSION, None), ('', DISCUSSION),
                                 ('https://news.ycombinator.com/item?id=54321', DISCUSSION),
                                 ('file:///private/secret', 'file:///private/secret'),
                                 (DISCUSSION + '&extra=1', DISCUSSION + '&extra=1'),
                                 (DISCUSSION + '#part', DISCUSSION + '#part'),
                                 ('https://news.ycombinator.com.evil.invalid/item?id=12345',
                                  'https://news.ycombinator.com.evil.invalid/item?id=12345')):
            with self.subTest(discussion=discussion):
                row = parse(rss(discussion=discussion, guid=guid))
                self.assertNotIn(hn_metadata.FIELD, row)
                self.assertEqual(row['title'], 'Complete headline')

    def test_structured_or_duplicate_entry_claims_are_not_flattened_or_chosen(self):
        for name in ('comments', 'guid'):
            for operation in ('duplicate', 'nested'):
                root = ET.fromstring(rss())
                entry = root.find('./channel/item')
                if operation == 'duplicate':
                    ET.SubElement(entry, name).text = DISCUSSION
                else:
                    ET.SubElement(entry.find(name), 'foreign').text = 'not scalar'
                with self.subTest(name=name, operation=operation):
                    self.assertNotIn(hn_metadata.FIELD, parse(ET.tostring(root)))

    def test_creator_is_optional_and_never_inferred_from_an_article_byline(self):
        for creator in (None, '', 'x' * 257, 'untrusted\nname'):
            row = metadata(parse(rss(creator=creator)))
            self.assertNotIn('submitter', row)
            self.assertEqual(row['points'], 150)
        root = ET.fromstring(rss(creator=None))
        ET.SubElement(root.find('./channel/item'), 'author').text = 'Article byline'
        self.assertNotIn('submitter', metadata(parse(ET.tostring(root))))
        boundary = metadata(parse(rss(creator='\U0001f600' * 256)))
        self.assertEqual(len(boundary['submitter']), 256)
        self.assertLess(len(json.dumps(boundary, ensure_ascii=False).encode()), 2048)

    def test_unknown_counts_are_missing_not_zero_and_real_zero_remains_available(self):
        missing = metadata(parse(rss('<p>Points: 500. # Comments: 100.</p>')))
        self.assertNotIn('points', missing)
        self.assertNotIn('comments', missing)
        zero = metadata(parse(rss(footer('0', '0'))))
        self.assertEqual((zero['points'], zero['comments']), (0, 0))

    def test_only_the_exact_matching_final_footer_supplies_counts(self):
        fake = footer('999', '888')
        row = metadata(parse(rss(fake + '<p>Complete story context.</p>' + footer())))
        self.assertEqual((row['points'], row['comments']), (150, 25))
        for body in (fake + '<p>Another ending.</p>', footer(url=DISCUSSION.replace('12345', '54321')),
                     '<p>Points: 150</p><p># Comments: 25</p>', footer() + '<script>extra</script>'):
            with self.subTest(body=body[-80:]):
                record = metadata(parse(rss(body)))
                self.assertNotIn('points', record)
                self.assertNotIn('comments', record)

    def test_malformed_or_oversized_counts_drop_counts_not_the_original_story(self):
        for count in ('-1', '1e3', 'true', '\u0661\u0665\u0660', '9' * 10, ' 150', '150.0'):
            for field in ('points', 'comments'):
                values = {field: count}
                body = '<p>OWN_ORIGINAL_END</p>' + footer(**values)
                with self.subTest(field=field, count=count):
                    row = parse(rss(body))
                    self.assertEqual(row['body'], body.strip())
                    self.assertNotIn('points', metadata(row))
                    self.assertNotIn('comments', metadata(row))
        record = metadata(parse(rss(footer('999999999', '999999999'))))
        self.assertEqual(record['points'], 999999999)

    def test_long_body_is_complete_but_optional_metadata_reads_only_a_fixed_tail(self):
        body = '<p>OWN_BEGIN</p>' + 'Complete context. ' * 100000 + '<p>OWN_END</p>' + footer()
        row = parse(rss(body))
        self.assertEqual(row['body'], body.strip())
        self.assertEqual(metadata(row)['points'], 150)

        class TailOnly(str):
            def __getitem__(self, key):
                self.assertion(key)
                return super().__getitem__(key)

        tail = TailOnly(body)
        tail.assertion = lambda key: self.assertEqual(key, slice(-512, None))
        entry = ET.fromstring(rss()).find('./channel/item')
        self.assertEqual(metadata(hn_metadata.rss_fields(entry, tail))['comments'], 25)

    def test_typed_recovery_and_primary_rss_retain_the_same_discussion_claims(self):
        record = hit(author='owned-submitter')
        recovered = hn_recovery.parse(payload(record), hn_recovery.Frontpage(count=10), record['created_at_i'] + 60)[0]
        self.assertEqual(metadata(recovered), metadata(parse(rss())))
        self.assertNotEqual(recovered['body'], parse(rss())['body'], 'original parser body formats are retained')

    def test_recovery_null_counts_are_not_relabelled_as_observed_zero(self):
        record = hit(points=None, num_comments=None)
        recovered = hn_recovery.parse(payload(record), hn_recovery.Frontpage(count=10), record['created_at_i'] + 60)[0]
        self.assertNotIn('points', metadata(recovered))
        self.assertNotIn('comments', metadata(recovered))
        for bad in (True, -1, 1000000000, '123'):
            record = metadata(hn_metadata.fields('12345', points=bad, comments=bad))
            self.assertNotIn('points', record)
            self.assertNotIn('comments', record)

    def test_metadata_only_refresh_preserves_native_flags_filter_columns_body_and_schema(self):
        data = rss()
        with mock.patch.object(hn_metadata, 'rss_fields', return_value={}):
            original = parse(data)
        incoming = parse(data)
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, SOURCE['id'], [original], 30)
            selected = dashboard.cached_items(connection, SOURCE['id'])[0]
            for flag in ('read', 'saved', 'hidden'):
                self.assertTrue(dashboard.set_item_flag(connection, SOURCE['id'], selected, flag, True))
            sql = ('SELECT item_id,read,saved,hidden,queue_story,queue_time,queue_title,queue_author,'
                   'queue_categories FROM items ORDER BY item_id')
            before = connection.execute(sql).fetchall()
            schema = connection.execute('PRAGMA table_info(items)').fetchall()
            dashboard.cache_items(connection, SOURCE['id'], [incoming], 30)
            self.assertEqual(connection.execute(sql).fetchall(), before)
            self.assertEqual(connection.execute('PRAGMA table_info(items)').fetchall(), schema)
            for raw, summary in connection.execute('SELECT data,summary FROM items').fetchall():
                self.assertEqual(metadata(json.loads(raw)), metadata(incoming))
                self.assertEqual(metadata(json.loads(summary)), metadata(incoming))
                self.assertEqual(json.loads(raw)['body'], incoming['body'])
        self.assertEqual(dashboard.filter_reason(SOURCE, incoming), '')

    def test_metadata_parsing_cannot_fetch_articles_or_media(self):
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('no network')), \
             mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('no media')):
            self.assertEqual(metadata(parse(rss()))['url'], DISCUSSION)
            self.assertEqual(hn_metadata.fields('file:///private/secret'), {})


if __name__ == '__main__':
    unittest.main()
