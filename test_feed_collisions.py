"""Conflicting publisher IDs must not discard notices or borrow their flags.

Generated RSS/Atom and disposable caches only; no provider or private data.
"""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import cache_jobs
import feed_identity
import flag_writes
from item_store import BodyStore, item_body
import rss_sources
from test_feed_identity import PAGE, SOURCE, URL, payload


def load(ids=('a', 'b'), *, atom=False, same_body=False, fragments=False, url=URL, links=True, images=False):
    root = ET.fromstring(payload(ids, atom=atom, same_body=same_body, same_date=True, links=links))
    prefix = rss_sources.ATOM if atom else ''
    for index, entry in enumerate(root.findall(prefix + 'entry' if atom else './channel/item')):
        entry.find(prefix + ('id' if atom else 'guid')).text = 'urn:owned:reused-id'
        if images:
            ET.SubElement(entry, rss_sources.MEDIA + 'thumbnail', url='https://images.invalid/' + ids[index] + '.png')
        if fragments:
            link = entry.find(prefix + 'link')
            if atom:
                link.set('href', PAGE + '#' + ids[index])
            else:
                link.text = PAGE + '#' + ids[index]
    return dashboard.load_feed(url, lambda _: ET.tostring(root))


class FeedCollisionTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def cache(self, rows):
        dashboard.cache_items(self.connection, SOURCE['id'], rows, 30)
        return dashboard.cached_items(self.connection, SOURCE['id'])

    def test_rss_and_atom_reused_ids_keep_distinct_complete_notices(self):
        for atom in (False, True):
            with self.subTest(atom=atom):
                self.connection.execute('DELETE FROM items').close()
                self.connection.commit()
                incoming = load(atom=atom)
                self.assertEqual(len({dashboard.item_id(SOURCE['id'], row) for row in incoming}), 2)
                self.assertEqual(len(dashboard.deduplicate_items(incoming)), 2)
                cached = self.cache(incoming)
                self.assertEqual(len(cached), 2)
                self.assertEqual([row['body'] for row in cached],
                                 ['OWN_RELEASE_a_COMPLETE_END', 'OWN_RELEASE_b_COMPLETE_END'])
                self.assertEqual(len(dashboard.deduplicate_items(cached)), 2)

    def test_exact_duplicate_records_still_share_one_identity_and_receipt(self):
        rows = load(same_body=True)
        self.assertTrue(all('_feed_variant_key' not in row for row in rows))
        self.assertEqual(len({dashboard.item_id(SOURCE['id'], row) for row in rows}), 1)
        self.assertEqual(len(self.cache(rows)), 1)

    def test_ordinary_single_id_edits_keep_existing_identity_and_flags(self):
        first = self.cache(load(('a',)))[0]
        dashboard.set_item_flag(self.connection, SOURCE['id'], first, 'saved', True)
        dashboard.set_item_flag(self.connection, SOURCE['id'], first, 'read', True)
        changed = load(('b',))[0]
        changed['title'] = 'Corrected headline'
        rows = self.cache([changed])
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['_item_id'], rows[0]['_read'], rows[0]['_saved']),
                         (first['_item_id'], '1', '1'))
        self.assertEqual(rows[0]['body'], 'OWN_RELEASE_b_COMPLETE_END')

    def test_reordering_narrow_windows_and_feed_query_changes_keep_flags_independent(self):
        first = self.cache(load())
        ids = {row['body']: row['_item_id'] for row in first}
        dashboard.set_item_flag(self.connection, SOURCE['id'], first[0], 'saved', True)
        dashboard.set_item_flag(self.connection, SOURCE['id'], first[0], 'read', True)
        for window in (('b', 'a'), ('b',), ('a',), ('a', 'b')):
            with self.subTest(window=window):
                rows = self.cache(load(window, url=URL + '?count=1'))
                self.assertEqual({row['body']: row['_item_id'] for row in rows}, ids)
                self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)
                selected = next(row for row in rows if row['body'] == 'OWN_RELEASE_a_COMPLETE_END')
                self.assertEqual((selected['_read'], selected['_saved']), ('1', '1'))
                other = next(row for row in rows if row['body'] == 'OWN_RELEASE_b_COMPLETE_END')
                self.assertEqual((other['_read'], other['_saved']), ('0', '0'))

    def test_first_collision_preserves_only_the_uniquely_matching_old_notice(self):
        first = self.cache(load(('b',)))[0]
        for flag in ('read', 'saved', 'hidden'):
            dashboard.set_item_flag(self.connection, SOURCE['id'], first, flag, True)
        incoming = load()
        self.cache(incoming)
        rows = self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items').fetchall()
        self.assertEqual(len(rows), 2)
        by_body = {json.loads(data)['body']: (identity, read, saved, hidden)
                   for identity, data, read, saved, hidden in rows}
        self.assertEqual(by_body['OWN_RELEASE_b_COMPLETE_END'], (first['_item_id'], 1, 1, 1))
        self.assertEqual(by_body['OWN_RELEASE_a_COMPLETE_END'][1:], (0, 0, 0))
        # Both raw (uncached) actions and later narrow refreshes must still
        # target the complete notice, not an arbitrary member of the reused ID.
        self.assertTrue(dashboard.set_item_flag(self.connection, SOURCE['id'], load(('a',))[0], 'saved', True))
        self.cache(load(('a',)))
        self.cache(load(('b',)))
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone(), (2,))
        self.assertEqual(self.connection.execute('SELECT SUM(saved),SUM(hidden) FROM items').fetchone(), (2, 1))

    def test_complete_legacy_match_preserves_flags_without_claiming_other_variant(self):
        old = {key: value for key, value in load(('b',))[0].items() if not key.startswith('_feed_')}
        first = self.cache([old])[0]
        dashboard.set_item_flag(self.connection, SOURCE['id'], first, 'saved', True)
        rows = self.cache(load())
        self.assertEqual(len(rows), 2)
        saved = [row for row in rows if row['_saved'] == '1']
        self.assertEqual([(row['_item_id'], row['body']) for row in saved],
                         [(first['_item_id'], 'OWN_RELEASE_b_COMPLETE_END')])

    def test_fragments_are_part_of_collision_evidence_not_a_shared_page_receipt(self):
        rows = self.cache(load(fragments=True, same_body=True))
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['url'] for row in rows}, {PAGE + '#a', PAGE + '#b'})
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)
        for window in (('a',), ('b',)):
            self.assertEqual(len(self.cache(load(window, fragments=True, same_body=True))), 2)

    def test_new_content_after_a_known_collision_does_not_take_another_variants_flags(self):
        first = self.cache(load())
        for row in first:
            dashboard.set_item_flag(self.connection, SOURCE['id'], row, 'saved', True)
        rows = self.cache(load(('c',)))
        self.assertEqual(len(rows), 3)
        new = next(row for row in rows if row['body'] == 'OWN_RELEASE_c_COMPLETE_END')
        self.assertEqual((new['_read'], new['_saved'], new['_hidden']), ('0', '0', '0'))
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 3)

    def test_old_grouped_read_receipt_is_stale_after_collision_is_discovered(self):
        first = self.cache(load(('b',)))[0]
        command = flag_writes.freeze(SOURCE['id'], first, 'read', True, dashboard.item_id)
        self.cache(load())
        self.assertIs(flag_writes.apply(self.connection, command), False)
        self.assertEqual(self.connection.execute('SELECT SUM(read) FROM items').fetchone(), (0,))

    def test_native_queues_keep_both_bodies_and_independent_flag_counts(self):
        self.cache(load())
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection, [SOURCE], bodies)) as store:
            store.tick(1792155600)
            rows = list(store.rows(view='ai-updates'))
            self.assertEqual(len(rows), 2)
            self.assertEqual(bodies.cache_stats()['misses'], 0)
            self.assertEqual({item_body(row) for row in rows},
                             {'OWN_RELEASE_a_COMPLETE_END', 'OWN_RELEASE_b_COMPLETE_END'})
            snapshot = store.flag_snapshot(rows[0])
            dashboard.set_item_flag(self.connection, SOURCE['id'], rows[0], 'read', True)
            store.flags_changed(snapshot, flag='read')
            self.assertEqual(store.counts(), store._count_values())
            self.assertEqual(self.connection.execute('SELECT SUM(read) FROM items').fetchone(), (1,))

    def test_uncached_actions_target_each_variant_and_reject_an_unseen_variant(self):
        first = self.cache(load(('b',)))[0]
        self.cache(load())
        for name in ('a', 'b'):
            raw = load((name,))[0]
            self.assertTrue(dashboard.set_item_flag(self.connection, SOURCE['id'], raw, 'saved', True))
            saved = self.connection.execute('SELECT data FROM items WHERE saved=1').fetchall()
            self.assertEqual([json.loads(row[0])['body'] for row in saved], ['OWN_RELEASE_' + name + '_COMPLETE_END'])
            self.assertTrue(dashboard.set_item_flag(self.connection, SOURCE['id'], raw, 'saved', False))
        self.assertFalse(dashboard.set_item_flag(self.connection, SOURCE['id'], load(('c',))[0], 'hidden', True))
        self.assertEqual(self.connection.execute('SELECT SUM(hidden),SUM(saved) FROM items').fetchone(), (0, 0))
        self.assertIn(first['_item_id'], [row[0] for row in self.connection.execute('SELECT item_id FROM items')])

    def test_uncached_bodyless_identity_cannot_acknowledge_a_known_collision(self):
        incoming = load()
        for index, row in enumerate(incoming):
            row['title'] = 'Model ' + str(index)
            row['body'] = ''
        self.cache(incoming)
        raw = incoming[0].copy()
        raw.pop('body')
        raw.pop('_feed_variant_key')
        with self.assertRaisesRegex(ValueError, 'complete record'):
            dashboard.set_item_flag(self.connection, SOURCE['id'], raw, 'read', True)
        self.assertEqual(self.connection.execute('SELECT SUM(read) FROM items').fetchone(), (0,))

    def test_ambiguous_preupgrade_flags_stay_in_history_even_after_narrow_windows(self):
        incoming = load(same_body=True, fragments=True)
        old = incoming[0].copy()
        old.pop('_feed_variant_key')
        old.pop('_feed_entry_key')
        first = self.cache([old])[0]
        dashboard.set_item_flag(self.connection, SOURCE['id'], first, 'saved', True)
        # Pre-upgrade records did not carry the full-record fingerprint. Two
        # equal bodies/dates but different fragments cannot identify this row.
        with self.connection:
            self.connection.execute("UPDATE items SET summary=json_remove(summary,'$._feed_content_key')").close()
        self.cache(incoming)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone(), (3,))
        rows = self.cache(load(('c',), same_body=True, fragments=True))
        self.assertEqual(len(rows), 4)
        self.assertEqual([row['_item_id'] for row in rows if row['_saved'] == '1'], [first['_item_id']])
        self.assertFalse(dashboard.set_item_flag(self.connection, SOURCE['id'],
                                                load(('d',), same_body=True, fragments=True)[0], 'hidden', True))
        self.assertEqual(self.connection.execute('SELECT SUM(hidden) FROM items').fetchone(), (0,))

    def test_body_only_collision_records_are_independently_readable(self):
        rows = self.cache(load(links=False))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not row.get('_feed_entry_key') for row in rows))
        self.assertTrue(dashboard.set_item_flag(self.connection, SOURCE['id'], rows[0], 'read', True))
        self.assertEqual(self.connection.execute('SELECT SUM(read) FROM items').fetchone(), (1,))

    def test_different_explicit_images_are_not_lost_when_text_matches(self):
        rows = self.cache(load(same_body=True, images=True))
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['image'] for row in rows},
                         {'https://images.invalid/a.png', 'https://images.invalid/b.png'})

    def test_prepared_imports_do_not_decode_article_json_on_the_cache_owner(self):
        first = self.cache(load(('b',)))[0]
        prepared = dashboard.prepare_cache_items(SOURCE['id'], load())
        original = json.loads
        def metadata_only(value, *args, **kwargs):
            self.assertNotIn('OWN_RELEASE_', value, 'article JSON decoded on the cache owner')
            return original(value, *args, **kwargs)
        with mock.patch.object(feed_identity.json, 'loads', metadata_only):
            dashboard.cache_items(self.connection, SOURCE['id'], prepared, 30)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone(), (2,))
        self.assertIn(first['_item_id'], [row[0] for row in self.connection.execute('SELECT item_id FROM items')])
        narrow = dashboard.prepare_cache_items(SOURCE['id'], load(('a',)))
        with mock.patch.object(feed_identity.json, 'loads', metadata_only):
            dashboard.cache_items(self.connection, SOURCE['id'], narrow, 30)

    def test_explicit_cached_addresses_are_not_redirected_to_a_matching_variant(self):
        for lazy in (False, True):
            with self.subTest(lazy=lazy):
                with self.connection:
                    self.connection.execute('DELETE FROM items').close()
                incoming = load(same_body=True, fragments=True)
                old = incoming[0].copy()
                old.pop('_feed_variant_key')
                old.pop('_feed_entry_key')
                first = self.cache([old])[0]
                with self.connection:
                    self.connection.execute("UPDATE items SET saved=1, summary=json_remove(summary,'$._feed_content_key')").close()
                self.cache(incoming)
                before = dict(self.connection.execute('SELECT item_id,updated_at FROM items'))
                with closing(BodyStore(self.connection)) as bodies:
                    rows = dashboard.cached_items(self.connection, SOURCE['id'], body_store=bodies if lazy else None)
                    explicit = next(row for row in rows if row['_item_id'] == first['_item_id'])
                    later = max(before.values()) + 300
                    with mock.patch.object(dashboard.time, 'time', return_value=later):
                        self.cache([explicit])
                after = dict(self.connection.execute('SELECT item_id,updated_at FROM items'))
                self.assertEqual(set(after), set(before))
                self.assertEqual([identity for identity in after if after[identity] != before[identity]], [first['_item_id']])
                self.assertEqual(self.connection.execute('SELECT item_id FROM items WHERE saved=1').fetchall(), [(first['_item_id'],)])

    def test_worker_sidecars_and_the_serial_refresh_packet_remain_immutable(self):
        prepared = dashboard.prepare_cache_items(SOURCE['id'], load())
        cache_jobs.Refresh(SOURCE['id'], prepared)
        row = prepared.rows[0]
        for sidecar in (row.feed._replace(variant='bad'), row.feed._replace(conflict=1)):
            with self.assertRaises(ValueError):
                cache_jobs.Refresh(SOURCE['id'], replace(prepared, rows=(row._replace(feed=sidecar),)))

    def test_identified_json_snapshots_get_the_same_collision_protection(self):
        incoming = load()
        for row in incoming:
            row.pop('_feed_variant_key')
            row.pop('_feed_entry_key')
        rows = self.cache(incoming)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)

    def test_late_metadata_rejection_rolls_back_recovered_rows_and_flags(self):
        incoming = load(same_body=True, fragments=True)
        old = incoming[0].copy()
        old.pop('_feed_variant_key')
        old.pop('_feed_entry_key')
        first = self.cache([old])[0]
        with self.connection:
            self.connection.execute("UPDATE items SET summary=json_remove(summary,'$._feed_content_key')").close()
            self.connection.execute('UPDATE items SET saved=1').close()
        before = self.connection.execute('SELECT * FROM items').fetchall(), self.connection.execute('SELECT * FROM source_state').fetchall()
        self.connection.execute("CREATE TRIGGER owned_reject_variant AFTER UPDATE OF summary ON items "
                                "WHEN NEW.item_id='" + first['_item_id'] + "' BEGIN SELECT RAISE(ABORT,'owned collision rejection'); END").close()
        with self.assertRaisesRegex(Exception, 'owned collision rejection'):
            self.cache(incoming)
        self.assertEqual((self.connection.execute('SELECT * FROM items').fetchall(),
                          self.connection.execute('SELECT * FROM source_state').fetchall()), before)

    def test_collision_lookup_uses_indexed_metadata_without_reading_articles(self):
        self.cache(load())
        prepared = dashboard.prepare_cache_items(SOURCE['id'], load(('a',)))
        details = []
        connection = self.connection
        class Probe:
            def execute(self, sql, arguments):
                details.extend(row[-1] for row in connection.execute('EXPLAIN QUERY PLAN ' + sql, arguments))
                return connection.execute(sql, arguments)
        def authorize(action, table, field, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field == 'data' else sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            found = feed_identity._lookup(Probe(), prepared, [(0, prepared.rows[0])])
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(len(found), 1)
        searches = [line for line in details if 'items' in line]
        self.assertTrue(searches, details)
        self.assertTrue(all('SEARCH items' in line for line in searches), details)


class CollisionIndexTests(unittest.TestCase):
    def test_known_index_upgrade_preserves_rows_without_reading_originals(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-collision-index-') as directory:
            path = Path(directory) / 'owned.sqlite3'
            with closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection, SOURCE['id'], load(('a',)), 30)
                before = connection.execute('SELECT * FROM items').fetchall()
                with connection:
                    connection.execute('DROP INDEX ' + feed_identity.INDEX).close()
                    connection.execute(f'CREATE INDEX {feed_identity.INDEX} ON items '
                                       f'(source_id, {feed_identity.PAGE}, {feed_identity.SPLIT}, {feed_identity.KEY}) '
                                       f'WHERE {feed_identity.predicate(dashboard.ITEM_SUMMARY_VERSION)}').close()
                def authorize(action, table, field, *_):
                    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field == 'data' else sqlite3.SQLITE_OK
                connection.set_authorizer(authorize)
                try:
                    with connection:
                        feed_identity.initialize(connection, dashboard.ITEM_SUMMARY_VERSION)
                finally:
                    connection.set_authorizer(None)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), before)
            with closing(dashboard.open_cache(path)) as connection:
                dashboard.cache_items(connection, SOURCE['id'], load(), 30)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone(), (2,))


if __name__ == '__main__':
    unittest.main()
