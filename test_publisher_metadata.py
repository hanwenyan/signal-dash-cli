"""Optional publisher claims must not change feed identity or queue policy."""
from contextlib import closing
import json
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import feed_versions
import rss_sources


URL = 'https://fixture.invalid/feed'
SOURCE = {'id': 'publisher-metadata', 'type': 'rss', 'title': 'Publisher', 'url': URL,
          'exclude_categories': '["Press Releases"]'}
PUBLISHED = 'Sun, 18 Oct 2026 01:00:00 GMT'
MODIFIED = 'Sun, 18 Oct 2026 03:00:00 GMT'


def rss(bodies=('Complete original body',), *, metadata=True, modified=MODIFIED, labels=('Press Releases',), flat=True):
    root = ET.Element('rss')
    channel = ET.SubElement(root, 'channel')
    for body in bodies:
        entry = ET.SubElement(channel, 'item')
        for tag, value in (('guid', 'one-reused-id'), ('title', 'Original headline'),
                           ('link', 'https://fixture.invalid/announcement'),
                           ('pubDate', PUBLISHED), ('description', body)):
            ET.SubElement(entry, tag).text = value
        if flat:
            ET.SubElement(entry, 'category').text = 'Technology'
        if metadata:
            ET.SubElement(entry, 'modDate').text = modified
            container = ET.SubElement(entry, 'categories')
            for label in labels:
                ET.SubElement(container, 'category').text = label
    return ET.tostring(root)


def parse(payload):
    return rss_sources.parse_feed(payload, base_url=URL)


class PublisherMetadataTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(dashboard.clear_content_caches)

    def test_extension_fields_are_separate_from_original_content_dates_and_filters(self):
        before = parse(rss(metadata=False))[0]
        after = parse(rss(labels=('Press Releases', 'Driving', 'Press Releases', '')))[0]
        self.assertEqual(after['_publisher_updated'], MODIFIED)
        self.assertEqual(json.loads(after['_publisher_categories']), ['Press Releases', 'Driving'])
        self.assertEqual({key: value for key, value in after.items() if not key.startswith('_publisher_')}, before)
        self.assertEqual(json.loads(after['categories']), ['Technology'])
        self.assertEqual(after['published'], PUBLISHED)
        self.assertEqual(dashboard.filter_reason(SOURCE, after), '')
        self.assertEqual(feed_versions.evidence(before), feed_versions.evidence(after))

    def test_atom_publication_and_update_are_preserved_separately(self):
        payload = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:owned:entry</id><title>Release</title><link href="https://fixture.invalid/release"/>
          <published>2026-10-17T01:00:00Z</published><updated>2026-10-18T03:00:00Z</updated>
          <category term="Research"/><content>Complete body</content></entry></feed>'''
        row = parse(payload)[0]
        self.assertEqual(row['published'], '2026-10-17T01:00:00Z')
        self.assertEqual(row['_publisher_updated'], '2026-10-18T03:00:00Z')
        self.assertEqual(json.loads(row['categories']), ['Research'])
        self.assertNotIn('_publisher_categories', row)
        fallback = parse(payload.replace(b'<published>2026-10-17T01:00:00Z</published>', b''))[0]
        self.assertEqual(fallback['published'], row['_publisher_updated'], 'existing Atom fallback changed')

    def test_rss_modification_date_does_not_invent_a_publication_date(self):
        root = ET.fromstring(rss())
        entry = root.find('./channel/item')
        entry.remove(entry.find('pubDate'))
        row = parse(ET.tostring(root))[0]
        self.assertEqual(row['published'], '')
        self.assertEqual(row['_publisher_updated'], MODIFIED)

    def test_missing_and_foreign_fields_remain_unknown(self):
        row = parse(rss(metadata=False))[0]
        self.assertNotIn('_publisher_updated', row)
        self.assertNotIn('_publisher_categories', row)
        root = ET.fromstring(rss(metadata=False))
        entry = root.find('./channel/item')
        ET.SubElement(entry, '{https://fixture.invalid/other}updated').text = MODIFIED
        group = ET.SubElement(entry, '{https://fixture.invalid/other}categories')
        ET.SubElement(group, '{https://fixture.invalid/other}category').text = 'Finance'
        self.assertEqual(parse(ET.tostring(root))[0], row)

    def test_metadata_only_refresh_preserves_flags_ids_and_original_bodies(self):
        for bodies in (('One body',), ('Distinct body A', 'Distinct body B')):
            with self.subTest(colliding=len(bodies) > 1), closing(dashboard.open_cache(':memory:')) as connection:
                original = parse(rss(bodies, metadata=False))
                dashboard.cache_items(connection, SOURCE['id'], original, 30)
                rows = dashboard.cached_items(connection, SOURCE['id'])
                selected = rows[0]
                for flag in ('read', 'saved', 'hidden'):
                    self.assertTrue(dashboard.set_item_flag(connection, SOURCE['id'], selected, flag, True))
                policy_sql = ('SELECT item_id, read, saved, hidden, queue_story, queue_time, '
                              'queue_title, queue_author, queue_categories FROM items ORDER BY item_id')
                before = connection.execute(policy_sql).fetchall()
                incoming = parse(rss(bodies))
                self.assertEqual([feed_versions.content_key('publisher', row) for row in original],
                                 [feed_versions.content_key('publisher', row) for row in incoming])
                dashboard.cache_items(connection, SOURCE['id'], incoming, 30)
                self.assertEqual(connection.execute(policy_sql).fetchall(), before)
                after = connection.execute('SELECT data,summary FROM items').fetchall()
                self.assertEqual({json.loads(data)['body'] for data, _ in after}, set(bodies))
                for data, summary in after:
                    for value in (json.loads(data), json.loads(summary)):
                        self.assertEqual(value['_publisher_updated'], MODIFIED)
                        self.assertEqual(json.loads(value['_publisher_categories']), ['Press Releases'])

    def test_sideband_changes_are_observable_without_claiming_new_publications(self):
        first, second = parse(rss()), parse(rss(modified='Mon, 19 Oct 2026 02:00:00 GMT', labels=('Blogs',)))
        self.assertNotEqual(rss_sources.snapshot_digest('owned', first), rss_sources.snapshot_digest('owned', second))
        self.assertEqual(feed_versions.evidence(first[0]), feed_versions.evidence(second[0]))
        self.assertEqual(dashboard.item_id(SOURCE['id'], first[0]), dashboard.item_id(SOURCE['id'], second[0]))

    def test_empty_and_structured_optional_values_are_omitted_not_flattened(self):
        empty = parse(rss(modified='  ', labels=('', '  ')))[0]
        self.assertNotIn('_publisher_updated', empty)
        self.assertNotIn('_publisher_categories', empty)
        root = ET.fromstring(rss())
        entry = root.find('./channel/item')
        ET.SubElement(entry.find('modDate'), 'value').text = 'not a scalar date'
        ET.SubElement(entry.find('categories/category'), 'value').text = 'not a scalar category'
        row = parse(ET.tostring(root))[0]
        self.assertNotIn('_publisher_updated', row)
        self.assertNotIn('_publisher_categories', row)
        self.assertEqual(row['body'], 'Complete original body')

    def test_category_count_and_node_budgets_omit_the_whole_optional_list(self):
        boundary = tuple(f'label-{index}' for index in range(32))
        self.assertEqual(json.loads(parse(rss(labels=boundary))[0]['_publisher_categories']), list(boundary))
        for labels in (boundary + ('extra',), ('same',) * 65):
            with self.subTest(nodes=len(labels)):
                row = parse(rss(labels=labels))[0]
                self.assertNotIn('_publisher_categories', row)
                self.assertEqual(row['_publisher_updated'], MODIFIED)
                self.assertEqual(row['body'], 'Complete original body')
        self.assertEqual(json.loads(parse(rss(labels=('same',) * 64))[0]['_publisher_categories']), ['same'])

    def test_label_date_and_utf8_budgets_do_not_return_truncated_claims(self):
        self.assertEqual(json.loads(parse(rss(labels=('x' * 256,)))[0]['_publisher_categories']), ['x' * 256])
        for labels in (('x' * 257,), tuple('\u754c' * 64 + str(index) for index in range(32))):
            row = parse(rss(labels=labels))[0]
            self.assertNotIn('_publisher_categories', row)
            self.assertEqual(row['body'], 'Complete original body')
        row = parse(rss(modified='x' * 129))[0]
        self.assertNotIn('_publisher_updated', row)
        self.assertEqual(row['published'], PUBLISHED)

    def test_optional_category_scan_honors_worker_cancellation(self):
        entry = ET.fromstring(rss(labels=tuple(f'label-{index}' for index in range(32)))).find('./channel/item')
        check = mock.Mock(side_effect=(None, RuntimeError('cancel optional metadata')))
        with self.assertRaisesRegex(RuntimeError, 'cancel optional metadata'):
            rss_sources._publisher_fields(entry, check)
        self.assertEqual(check.call_count, 2)

    def test_metadata_urls_are_labels_not_media_or_fetch_authority(self):
        row = parse(rss(labels=('file:///private/secret.png', 'https://images.invalid/extra.png')))[0]
        self.assertEqual(json.loads(row['_publisher_categories']),
                         ['file:///private/secret.png', 'https://images.invalid/extra.png'])
        dashboard.enrich_media(row)
        self.assertFalse(any(row.get(key) for key in ('image', 'images', 'video')))


if __name__ == '__main__':
    unittest.main()
