"""Complete duplicate groups with linear aggregation, unchanged identities/flags."""
from contextlib import closing
import copy
import json
import random
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore, item_body
import story_keys


def row(number, *, url='https://fixture.invalid/shared', **fields):
    return {'title': 'POST_' + str(number), 'source': 'Source ' + str(number % 4),
            'url': url, 'body': 'OWN_' + str(number) + '_END', '_kind': 'feed',
            '_read': '0', '_saved': '0', **fields}


def reference(items):
    """Eager aggregation oracle, with the independent leading-original rule."""
    result, positions = [], {}
    for item in items:
        canonical = dashboard.story_url(item)
        key = story_keys.group_key(item, canonical)
        if not key or key not in positions:
            if key:
                positions[key] = len(result)
            result.append(item)
            continue
        index = positions[key]
        current = result[index]
        grouped = current.get('_group_items')
        members = list(grouped) if isinstance(grouped, list) else [current]
        members.append(item)
        group = dict(current)
        group['_group_items'] = members
        group['_dedupe_count'] = str(len(members))
        group['_source_links'] = json.dumps([{'source': member.get('source', ''), 'url': member.get('url', '')}
                                             for member in members])
        group['source'] = ' + '.join(dict.fromkeys(member.get('source', '') for member in members if member.get('source')))
        group['_read'] = '1' if all(member.get('_read') == '1' for member in members) else '0'
        group['_saved'] = '1' if any(member.get('_saved') == '1' for member in members) else '0'
        for field in ('_reddit_id', 'image', 'images', 'video'):
            if not group.get(field):
                group[field] = next((member.get(field, '') for member in members if member.get(field)), '')
        result[index] = group
    return result


class AggregationTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_sparse_results_keep_input_order_and_ungrouped_object_identity(self):
        items = [row(0), row(1, url='https://fixture.invalid/other'), row(2), row(3, url='')]
        original = copy.deepcopy(items)
        result = dashboard.deduplicate_items(items)
        self.assertEqual(result, reference(items))
        self.assertEqual([item['title'] for item in result], ['POST_0', 'POST_1', 'POST_3'])
        self.assertIs(result[1], items[1])
        self.assertIs(result[2], items[3])
        self.assertIsNot(result[0], items[0])
        self.assertTrue(all(member is expected for member, expected in zip(result[0]['_group_items'], (items[0], items[2]))))
        self.assertEqual(items, original)

    def test_final_aggregate_preserves_lead_content_media_priority_flags_and_source_links(self):
        items = [row(0, source='One', _read='1'),
                 row(1, source='Two', _read='0', _saved='1', image='FIRST_IMAGE', _reddit_id='first-id'),
                 row(2, source='One', image='LATER_IMAGE', video='VIDEO', images='["GALLERY"]')]
        group = dashboard.deduplicate_items(items)[0]
        self.assertEqual(group, reference(items)[0])
        self.assertEqual((group['title'], group['body'], group['source']), ('POST_0', 'OWN_0_END', 'One + Two'))
        self.assertEqual((group['_read'], group['_saved'], group['_dedupe_count']), ('0', '1', '3'))
        self.assertEqual((group['image'], group['video'], group['images'], group['_reddit_id']),
                         ('FIRST_IMAGE', 'VIDEO', '["GALLERY"]', 'first-id'))
        self.assertEqual(json.loads(group['_source_links']),
                         [{'source': item['source'], 'url': item['url']} for item in items])

    def test_existing_lead_media_and_arbitrary_metadata_are_not_replaced(self):
        items = [row(0, image='LEAD_IMAGE', _reddit_id='LEAD_REDDIT', custom='OWN_VALUE'),
                 row(1, image='OTHER_IMAGE', _reddit_id='OTHER_REDDIT'), row(2)]
        group = dashboard.deduplicate_items(items)[0]
        self.assertEqual(group, reference(items)[0])
        self.assertEqual((group['image'], group['_reddit_id'], group['custom']), ('LEAD_IMAGE', 'LEAD_REDDIT', 'OWN_VALUE'))

    def test_already_grouped_leading_members_are_copied_once_without_flattening_later_groups(self):
        leaves = [row(index) for index in range(5)]
        lead = {**leaves[0], '_group_items': leaves[:2], 'source': 'PRE_GROUPED'}
        later = {**leaves[3], '_group_items': leaves[3:], 'source': 'LATER_GROUP'}
        items = [lead, leaves[2], later]
        original = copy.deepcopy(items)
        group = dashboard.deduplicate_items(items)[0]
        self.assertEqual(group, reference(items)[0])
        self.assertEqual(group['_group_items'], [leaves[0], leaves[1], leaves[2], later])
        self.assertIsNot(group['_group_items'], lead['_group_items'])
        self.assertEqual(items, original)

    def test_empty_preexisting_group_and_repeated_dictionary_aliases_keep_existing_semantics(self):
        for items in ([row(0, _group_items=[]), row(1), row(2)], [row(0)] * 4):
            with self.subTest(size=len(items)):
                original = copy.deepcopy(items)
                self.assertEqual(dashboard.deduplicate_items(items), reference(items))
                self.assertEqual(items, original)

    def test_shared_entry_key_keeps_the_leading_original_destination_and_body(self):
        items = [row(index, url='https://fixture.invalid/' + str(index), _feed_entry_key='e' * 64)
                 for index in range(5)]
        group = dashboard.deduplicate_items(items)[0]
        self.assertEqual(group, reference(items)[0])
        self.assertEqual((group['url'], group['body']), ('https://fixture.invalid/0', 'OWN_0_END'))

    def test_release_revisions_shared_entry_ids_and_mail_exclusions_remain_distinct(self):
        first = row(0, _kind='release-note', url='https://fixture.invalid/notes#release', _note_digest='a' * 64)
        second = row(1, _kind='release-note', url=first['url'], _note_digest='b' * 64)
        items = [first, second, row(2, _feed_entry_key='e' * 64), row(3, _feed_entry_key='f' * 64),
                 row(4, _kind='gmail'), row(5, _kind='gmail')]
        result = dashboard.deduplicate_items(items)
        self.assertEqual(result, reference(items))
        self.assertEqual(len(result), 6)
        self.assertTrue(all(original is actual for original, actual in zip(items, result)))

    def test_full_serialization_occurs_once_per_group_instead_of_once_per_duplicate(self):
        items = [row(index, url='https://fixture.invalid/' + str(index % 3)) for index in range(1500)]
        with mock.patch.object(dashboard.json, 'dumps', wraps=json.dumps) as dumps:
            result = dashboard.deduplicate_items(items)
        self.assertEqual(dumps.call_count, 3)
        self.assertEqual([len(group['_group_items']) for group in result], [500, 500, 500])
        self.assertEqual(result, reference(items))

    def test_member_metadata_access_grows_linearly_with_complete_group_size(self):
        class Counted(dict):
            calls = 0
            def get(self, *args):
                type(self).calls += 1
                return super().get(*args)
        calls = []
        for size in (150, 1500):
            items = [Counted(row(index)) for index in range(size)]
            Counted.calls = 0
            result = dashboard.deduplicate_items(items)
            calls.append(Counted.calls)
            self.assertEqual(len(result[0]['_group_items']), size)
            self.assertLess(Counted.calls, 32 * size + 100)
        self.assertLess(calls[1], 11 * calls[0])

    def test_generated_metadata_and_grouped_leads_match_the_eager_reference_exactly(self):
        rng = random.Random(24)
        for number in range(150):
            items = []
            for index in range(rng.randrange(1, 35)):
                kind = rng.choice(('feed', 'feed', 'model', 'release-note', 'gmail'))
                item = row(index, url=rng.choice(('', 'https://fixture.invalid/a', 'http://www.fixture.invalid/a/',
                                                'https://fixture.invalid/b?utm_source=fixture',
                                                'https://fixture.invalid/notes#release')),
                           source=rng.choice(('', 'A', 'B', '日本語')), _kind=kind,
                           _read=rng.choice(('0', '1', '', 1)), _saved=rng.choice(('0', '1', '', 1)),
                           image=rng.choice(('', 'IMAGE')), video=rng.choice(('', 'VIDEO')))
                if kind == 'release-note':
                    item['_note_digest'] = rng.choice(('a' * 64, 'b' * 64, 'bad'))
                if kind == 'feed' and rng.randrange(6) == 0:
                    item['_feed_entry_key'] = rng.choice(('c' * 64, 'd' * 64))
                if rng.randrange(8) == 0:
                    item['_group_items'] = [row(100 + index), row(200 + index)]
                items.append(item)
            original = copy.deepcopy(items)
            with self.subTest(sample=number):
                self.assertEqual(dashboard.deduplicate_items(items), reference(items))
                self.assertEqual(items, original)


class QueueAggregationTests(unittest.TestCase):
    def test_complete_lazy_membership_and_confirmed_flags_remain_view_scoped(self):
        sources = [{'id': identity, 'title': identity, 'type': 'rss', 'group': 'AI labs & APIs',
                    'include_in_overview': 'False' if identity == 'browse' else 'True'}
                   for identity in ('a', 'b', 'browse')]
        with closing(dashboard.open_cache(':memory:')) as connection:
            for source in sources:
                dashboard.cache_items(connection, source['id'],
                                      [row(index, source=source['title'], body='OWN_' + source['id'] + '_' + str(index) + '_END')
                                       for index in range(120)], 30)
            with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                before = connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()
                with mock.patch.object(bodies, 'read', side_effect=AssertionError('aggregation loaded an article body')):
                    groups = list(store.rows(view='unread'))
                    self.assertEqual(len(groups), 1)
                    group = groups[0]
                    self.assertEqual(len(group['_group_items']), 240)
                    self.assertEqual({member['_source_id'] for member in group['_group_items']}, {'a', 'b'})
                self.assertEqual(item_body(group), 'OWN_a_0_END')
                self.assertEqual(connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall(), before)
                for flag, value, count in (('saved', True, 1), ('read', True, 0), ('read', False, 1), ('hidden', True, 0)):
                    snapshot = store.flag_snapshot(group)
                    self.assertIsNot(dashboard.set_item_flag(connection, 'combined', group, flag, value), False)
                    store.flags_changed(snapshot, flag=flag)
                    self.assertEqual(len(store.rows(view='unread')), count)
                    self.assertEqual(store.counts(), store._count_values())
                self.assertEqual(connection.execute("SELECT SUM(read),SUM(saved),SUM(hidden) FROM items WHERE source_id='browse'").fetchone(), (0, 0, 0))
                self.assertEqual(connection.execute("SELECT SUM(saved),SUM(hidden) FROM items WHERE source_id IN ('a','b')").fetchone(), (240, 240))


if __name__ == '__main__':
    unittest.main()
