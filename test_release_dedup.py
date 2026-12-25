"""Different complete release-note revisions must never share a read receipt."""
from contextlib import closing, contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import item_cache
import dashboard
import feed_sources
from item_store import BodyStore, item_body
import queue_search
import queue_store
import release_sources
import story_keys
from test_api_archives import PROVIDERS, archive, source
from test_dashboard import TerminalHarness

def notes(provider, *, changed=False, financial=False):
    payload = archive(provider, 1).replace(b'OWN_0_END', b'OLD_NOTE_VERSION_END')
    if changed:
        payload = payload.replace(b'OLD_NOTE_VERSION_END', b'NEW_MODEL_RELEASE_END')
    if financial:
        payload = payload.replace(b'NOTE 0', b'Lab raises $2B')
    return feed_sources.parse_index(provider, payload)


def sources(provider):
    return [{**source(provider), 'id': identity, 'title': identity, 'group': 'AI labs & APIs'}
            for identity in ('first', 'second')]


@contextmanager
def fixture(provider='gemini-api', *, same=False, path=':memory:'):
    configured = sources(provider)
    with closing(dashboard.open_cache(path)) as connection:
        for candidate, rows in zip(configured, (notes(provider), notes(provider, changed=not same, financial=not same))):
            dashboard.cache_items(connection, candidate['id'], rows, 30)
        with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, configured, bodies)) as store:
            yield connection, bodies, store, configured
    dashboard.clear_content_caches()


def snapshot(connection):
    return connection.execute('SELECT source_id,item_id,position,data,read,saved,hidden,updated_at FROM items ORDER BY source_id,item_id').fetchall()


def physical(connection, configured):
    return [{**candidate, '_items': dashboard.cached_items(connection, candidate['id'])} for candidate in configured]


class ReleaseRevisionDedupTests(unittest.TestCase):
    def test_version_keys_fit_existing_page_packet_bounds_even_with_long_original_urls(self):
        item = notes('gemini-api')[0]
        url = 'https://fixture.invalid/' + 'a' * 800 + '#entry'
        key = story_keys.group_key(item, url)
        self.assertLessEqual(len(key), 80)
        self.assertLessEqual(queue_store.PAGE_SIZE * (6 * len('url:' + key) + 160), queue_store.KEY_PACKET_BYTES)
        self.assertNotEqual(key, story_keys.group_key(item, url + '-other'))
        self.assertNotEqual(key, story_keys.group_key({**item, '_note_digest': 'f' * 64}, url))
        self.assertEqual(story_keys.group_key(item, ''), '')

    def test_different_complete_revisions_remain_separate_in_list_and_native_queues(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), fixture(provider) as (connection, bodies, store, configured):
                before = snapshot(connection)
                now = dashboard.timestamp_seconds(notes(provider)[0]['published']) + 12 * 3600
                for view in ('ai-updates', 'unread', 'today', 'topic:ai labs & apis'):
                    store.tick(now)
                    rows = list(store.rows(view=view))
                    oracle = dashboard.view_items(view, physical(connection, configured), now=now)
                    self.assertEqual(len(rows), 2)
                    self.assertEqual([row['_item_id'] for row in rows], [row['_item_id'] for row in oracle])
                    self.assertTrue(all('_group_items' not in row for row in rows))
                self.assertEqual(bodies.cache_stats()['misses'], 0)
                self.assertIn('OLD_NOTE_VERSION_END', item_body(rows[0]))
                self.assertIn('NEW_MODEL_RELEASE_END', item_body(rows[1]))
                self.assertEqual(dashboard.story_url(rows[0]), dashboard.story_url(rows[1]))
                self.assertEqual(snapshot(connection), before)

    def test_autoread_of_old_revision_keeps_unseen_ai_and_finance_update_unread(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), fixture(provider) as (connection, _, store, _):
                rows = store.rows(view='ai-updates')
                old = rows[0]
                self.assertNotIn('NEW_MODEL_RELEASE_END', item_body(old))
                self.assertEqual(len(store.rows(view='finance-updates')), 1)
                previous = store.flag_snapshot(old)
                self.assertEqual(dashboard.mark_item_read_on_leave(connection, {'id': 'updates', 'view': 'ai-updates'}, old, 0, 1), 0)
                store.flags_changed(previous, flag='read')
                remaining = list(store.rows(view='ai-updates'))
                self.assertEqual(len(remaining), 1)
                self.assertIn('NEW_MODEL_RELEASE_END', item_body(remaining[0]))
                self.assertEqual(len(store.rows(view='finance-updates')), 1)
                self.assertEqual(store.counts(), store._count_values())
                self.assertEqual(connection.execute('SELECT source_id,read,saved,hidden FROM items ORDER BY source_id').fetchall(),
                                 [('first', 1, 0, 0), ('second', 0, 0, 0)])

    def test_identical_revisions_still_group_read_together_and_keep_a_real_destination(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), fixture(provider, same=True) as (connection, _, store, _):
                rows = store.rows(view='ai-updates')
                self.assertEqual(len(rows), 1)
                group = rows[0]
                self.assertEqual(group['_dedupe_count'], '2')
                self.assertEqual(group['url'], dashboard.story_url(group))
                self.assertTrue(group['url'].startswith('https://'))
                self.assertNotIn('note:', group['url'])
                previous = store.flag_snapshot(group)
                dashboard.mark_item_read_on_leave(connection, {'id': 'updates', 'view': 'ai-updates'}, group, 0, 1)
                store.flags_changed(previous, flag='read')
                self.assertEqual(len(store.rows(view='ai-updates')), 0)
                self.assertEqual(connection.execute('SELECT read FROM items').fetchall(), [(1,), (1,)])
                self.assertEqual(store.counts(), store._count_values())

    def test_save_hide_and_warm_badges_apply_only_to_the_selected_revision(self):
        with fixture() as (connection, bodies, store, _):
            old = store.rows(view='ai-updates')[0]
            for flag, value, count in (('saved', True, 2), ('hidden', True, 1), ('hidden', False, 2)):
                with self.subTest(flag=flag, value=value):
                    before = store.flag_snapshot(old)
                    dashboard.set_item_flag(connection, 'updates', old, flag, value)
                    store.flags_changed(before, flag=flag)
                    self.assertEqual(len(store.rows(view='ai-updates')), count)
                    self.assertEqual(len(store.rows(view='finance-updates')), 1)
                    self.assertEqual(store.counts(), store._count_values())
            self.assertEqual(connection.execute('SELECT saved,hidden FROM items WHERE source_id="second"').fetchone(), (0, 0))
            self.assertEqual(bodies.cache_stats()['misses'], 0)

    def test_refresh_split_preserves_selection_of_the_updated_member_without_body_reads(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider), fixture(provider, same=True) as (connection, bodies, store, _):
                previous = store.rows(source_id='second')[0]
                combined = store.rows(view='ai-updates')
                combined[0]
                store.counts()
                prepared = dashboard.prepare_cache_items('second', notes(provider, changed=True, financial=True))
                before = store.source_snapshot('second', prepared)
                dashboard.cache_items(connection, 'second', prepared, 30)
                store.source_changed(before)
                with mock.patch.object(bodies, 'read', side_effect=AssertionError('body read while selecting')):
                    combined[0]  # Warm an old-version peer at the tempting but wrong hint.
                    index = dashboard.selected_item_index(combined, previous, hint=0)
                    self.assertEqual(index, 1)
                    self.assertEqual(combined[index]['_source_id'], 'second')
                    self.assertEqual(store.counts(), store._count_values())

    def test_changed_fingerprints_beyond_identical_excerpts_still_remain_separate(self):
        provider = 'gemini-api'
        payload = archive(provider, 1).replace(b'OWN_0_END', b'LONG_BODY ' * 100 + b'OLD_TAIL')
        with mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
            old = feed_sources.parse_index(provider, payload)
            new = feed_sources.parse_index(provider, payload.replace(b'OLD_TAIL', b'NEW_TAIL'))
        self.assertEqual(old[0]['body'], new[0]['body'])
        self.assertNotEqual(old[0]['_note_digest'], new[0]['_note_digest'])
        configured = sources(provider)
        with closing(dashboard.open_cache(':memory:')) as connection:
            for candidate, rows in zip(configured, (old, new)):
                dashboard.cache_items(connection, candidate['id'], rows, 30)
            with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, configured, bodies)) as store:
                self.assertEqual(len(store.rows(view='ai-updates')), 2)

    def test_unknown_note_versions_do_not_merge_into_a_known_revision(self):
        configured = sources('gemini-api')
        for unknown in ('', 'not-a-fingerprint', 'A' * 64):
            with self.subTest(unknown=unknown), closing(dashboard.open_cache(':memory:')) as connection:
                old, new = notes('gemini-api'), notes('gemini-api')
                old[0]['_note_digest'] = unknown
                for candidate, rows in zip(configured, (old, new)):
                    dashboard.cache_items(connection, candidate['id'], rows, 30)
                with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, configured, bodies)) as store:
                    self.assertEqual(len(store.rows(view='ai-updates')), 2)

    def test_ordinary_fragment_routes_and_unknown_note_revisions_stay_distinct(self):
        rows = [{'title': 'One', 'body': 'BODY_ONE', 'url': 'https://fixture.invalid/article#first'},
                {'title': 'Two', 'body': 'BODY_TWO', 'url': 'https://fixture.invalid/article#second'}]
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)
        for row in rows:
            row.update(_kind='release-note', url='https://fixture.invalid/article#same', _note_digest='bad')
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)
        for row in rows:
            row['_release_scope'] = 'model'
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)

    def test_failed_refresh_then_retry_splits_versions_atomically_and_rejects_a_stale_group_receipt(self):
        with fixture(same=True) as (connection, _, store, configured):
            old_group = store.rows(view='ai-updates')[0]
            before = snapshot(connection)
            prepared = dashboard.prepare_cache_items('second', notes('gemini-api', changed=True, financial=True))
            counts = store.source_snapshot('second', prepared)
            with connection:
                connection.execute("CREATE TRIGGER reject_commit BEFORE INSERT ON source_state BEGIN SELECT RAISE(ABORT,'controlled'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                dashboard.commit_source_refresh(connection, configured[1], dashboard.SourceRefresh(prepared))
            self.assertEqual(snapshot(connection), before)
            self.assertEqual(len(store.rows(view='ai-updates')), 1)
            with connection:
                connection.execute('DROP TRIGGER reject_commit')
            dashboard.commit_source_refresh(connection, configured[1], dashboard.SourceRefresh(prepared))
            store.source_changed(counts)
            self.assertEqual(len(store.rows(view='ai-updates')), 2)
            current = snapshot(connection)
            self.assertIs(dashboard.set_item_flag(connection, 'updates', old_group, 'read', True), False)
            self.assertEqual(snapshot(connection), current)
            self.assertEqual(store.counts(), store._count_values())

    def test_body_search_keeps_distinct_revisions_and_resolves_versioned_fallback_keys(self):
        with tempfile.TemporaryDirectory() as directory, fixture(path=Path(directory) / 'cache.sqlite3') as (_, _, store, _):
            search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                                             deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
            try:
                rows = store.rows(view='ai-updates')
                search.update(rows, 'END')
                deadline = time.monotonic() + 4
                while search.pending and time.monotonic() < deadline:
                    search.update(rows, 'END')
                    time.sleep(.005)
                self.assertFalse(search.pending)
                self.assertFalse(search.error)
                self.assertEqual(len(search.items), 2)
                previous = {**search.items[1], '_source_id': 'removed-source'}
                self.assertEqual(search.items.find_index(previous), 1)
                self.assertIn('NEW_MODEL_RELEASE_END', item_body(search.items[1]))
            finally:
                search.close()


class ReleaseRevisionMigrationTests(unittest.TestCase):
    def legacy(self, path):
        configured = sources('gemini-api')
        ensure = dashboard.cache_projection.ensure_index
        def legacy_index(connection, name, columns, predicate, *args, **kwargs):
            historical = {'items_queue_story': 'queue_story, source_id, position',
                          'items_unread_order': 'read, COALESCE(queue_time,0) DESC, source_id, position'}
            if name in historical:
                return ensure(connection, name, historical[name], predicate)
            return ensure(connection, name, columns, predicate, *args, **kwargs)
        with mock.patch.object(queue_store, 'PROJECTION_VERSION', 2), \
                mock.patch.object(item_cache, 'ITEM_SUMMARY_VERSION', 1), \
                mock.patch.object(dashboard.cache_projection, 'ensure_index', legacy_index), \
                closing(dashboard.open_cache(path)) as connection:
            for candidate, rows in zip(configured, (notes('gemini-api'), notes('gemini-api', changed=True, financial=True))):
                dashboard.cache_items(connection, candidate['id'], rows, 30)
            with connection:
                connection.execute("UPDATE items SET queue_story=json_extract(summary,'$._story_url'), saved=1, read=1 WHERE source_id='first'")
                connection.execute("UPDATE items SET queue_story=json_extract(summary,'$._story_url'), hidden=1 WHERE source_id='second'")
                connection.execute('CREATE INDEX custom_keep ON items(saved,item_id)')
            before = snapshot(connection), connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()
        return configured, before

    def test_v2_upgrade_repairs_only_derived_keys_without_bodies_flags_or_http_state_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.sqlite3'
            configured, before = self.legacy(path)
            self.assertGreater(queue_store.PROJECTION_VERSION, 2)
            with closing(dashboard.open_cache(path)) as connection:
                def authorize(action, table, column, *_):
                    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and column == 'data' else sqlite3.SQLITE_OK
                connection.set_authorizer(authorize)
                try:
                    with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, configured, bodies)) as store:
                        self.assertEqual(len(store.rows(view='saved')), 1)
                finally:
                    connection.set_authorizer(None)
                self.assertEqual((snapshot(connection), connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()), before)
                self.assertEqual({row[0] for row in connection.execute('SELECT queue_version FROM items')}, {queue_store.PROJECTION_VERSION})
                keys = [row[0] for row in connection.execute('SELECT queue_story FROM items')]
                self.assertEqual(len(set(keys)), 2)
                self.assertIsNotNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='custom_keep'").fetchone())
                changes = connection.total_changes
                with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, configured, bodies)):
                    pass
                self.assertEqual(connection.total_changes, changes)

    def test_unknown_reserved_index_rolls_back_the_entire_derived_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.sqlite3'
            self.legacy(path)
            with closing(sqlite3.connect(path)) as connection:
                with connection:
                    connection.execute('DROP INDEX items_author_filter')
                    connection.execute('CREATE INDEX items_author_filter ON items(saved)')
                before = snapshot(connection), connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
            with self.assertRaisesRegex(ValueError, 'reserved derived queue index'):
                dashboard.open_cache(path)
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual((snapshot(connection), connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()), before)

    def test_prepared_v2_results_cannot_publish_into_current_projection(self):
        with fixture() as (connection, _, _, _):
            before = snapshot(connection)
            prepared = replace(dashboard.prepare_cache_items('first', notes('gemini-api')), projection_version=2)
            with self.assertRaisesRegex(ValueError, 'current metadata version'):
                dashboard.cache_items(connection, 'first', prepared, 30)
            self.assertEqual(snapshot(connection), before)


class ReleaseRevisionTerminalTests(unittest.TestCase):
    def test_arrow_and_mouse_navigation_preserve_unseen_revision_and_render_its_own_body(self):
        for motion in (b'\x1b[Cj', b'\x1b[<65;40;5M\x1b[<0;40;4M'):
            with self.subTest(motion=motion), tempfile.TemporaryDirectory(prefix='signal-dash-revisions-') as directory:
                root = Path(directory)
                cache, config = root / 'cache.sqlite3', root / 'config.toml'
                configured = sources('gemini-api')
                config.write_text('\n'.join('[[sources]]\nunread_days=0\n' + '\n'.join(f'{key}={json.dumps(value)}' for key, value in candidate.items())
                                           for candidate in configured))
                with closing(dashboard.open_cache(cache)) as connection:
                    for candidate, rows in zip(configured, (notes('gemini-api'), notes('gemini-api', changed=True, financial=True))):
                        dashboard.cache_items(connection, candidate['id'], rows, 30)
                bootstrap = '''
import dashboard,json
workers,seen=[],[]
initialize,draw,schedule=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.RefreshSchedule
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def deferred(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    if args[1][args[2]].get('view')=='ai-updates':
        height,width=args[0].getmaxyx()
        left=dashboard.pane_layout(width)[1]+2
        cells=b'\\n'.join(args[0].instr(row,left,width-left-1) for row in range(2,height-2))
        for marker,label in ((b'OLD_NOTE_VERSION_END','OLD'),(b'NEW_MODEL_RELEASE_END','NEW')):
            if marker in cells and label not in seen:
                seen.append(label)
                print('REVISION_'+label+'_READY',flush=True)
    return result
dashboard.BackgroundWorker.__init__=init
dashboard.draw=frame
dashboard.RefreshSchedule=deferred
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('REVISIONS_CLOSED_'+json.dumps(seen),flush=True)
'''
                with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'SOURCES')
                    terminal.select_source('__ai-updates__')
                    terminal.read_until(b'REVISION_OLD_READY')
                    terminal.write(motion)
                    terminal.read_until(b'REVISION_NEW_READY')
                    terminal.write(b'q')
                    terminal.read_until(b'REVISIONS_CLOSED_')
                    self.assertEqual(terminal.wait(), 0)
                    self.assertIn(b'["OLD", "NEW"]', terminal.output)
                with closing(dashboard.open_cache(cache)) as connection:
                    self.assertEqual(connection.execute('SELECT source_id,read,saved,hidden FROM items ORDER BY source_id').fetchall(),
                                     [('first', 1, 0, 0), ('second', 0, 0, 0)])


if __name__ == '__main__':
    unittest.main()
