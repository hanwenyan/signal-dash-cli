"""Fixed-anchor note edits must not remain read or accept stale read receipts."""
import contextlib
import copy
import curses
import json
import sqlite3
import unittest
from unittest import mock

import dashboard
import feed_sources
import release_sources
from item_store import BodyStore, item_body
from test_api_archives import PROVIDERS, archive, source
from test_dashboard import GridWindow


def notes(provider, *, edit=False, count=3):
    payload = archive(provider, count)
    if edit:
        payload = payload.replace(b'OWN_0_END', b'NEW_MODEL_RELEASE_END')
    return feed_sources.parse_index(provider, payload)


class ReleaseReviewTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def stored(self, provider):
        return self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items '
                                       'WHERE source_id=? ORDER BY position', (provider,)).fetchall()

    def seed_read(self, provider, rows=None):
        rows = notes(provider) if rows is None else rows
        dashboard.cache_items(self.connection, provider, rows, 30)
        cached = dashboard.cached_items(self.connection, provider)
        for row in cached:
            dashboard.set_item_flag(self.connection, provider, row, 'read', True)
        return cached

    def test_changed_notes_become_unread_without_changing_identity_save_hide_or_row_count(self):
        for provider in PROVIDERS:
            for saved, hidden in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(provider=provider, saved=saved, hidden=hidden), \
                        contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                    old, changed = notes(provider), notes(provider, edit=True)
                    dashboard.cache_items(connection, provider, old, 30)
                    cached = dashboard.cached_items(connection, provider)
                    for row in cached:
                        dashboard.set_item_flag(connection, provider, row, 'read', True)
                    for flag, value in (('saved', saved), ('hidden', hidden)):
                        dashboard.set_item_flag(connection, provider, cached[0], flag, value)
                    dashboard.cache_items(connection, provider, changed, 30)
                    rows = connection.execute('SELECT item_id,read,saved,hidden,data FROM items '
                                              'WHERE source_id=? ORDER BY position', (provider,)).fetchall()
                    self.assertEqual([row[0] for row in rows], [dashboard.item_id(provider, row) for row in old])
                    self.assertEqual([row[1] for row in rows], [0, 1, 1])
                    self.assertEqual(rows[0][2:4], (int(saved), int(hidden)))
                    self.assertIn('NEW_MODEL_RELEASE_END', json.loads(rows[0][4])['body'])
                    self.assertEqual(len(rows), len(old))

    def test_unchanged_content_and_non_content_metadata_keep_read_flags(self):
        for provider in PROVIDERS:
            cached = self.seed_read(provider)
            incoming = notes(provider)
            incoming[0].update(source='Renamed source', published='2026-10-09', _date_basis='publisher day')
            incoming[0]['body'] += '\nNon-content reader explanation changed.'
            with self.subTest(provider=provider):
                dashboard.cache_items(self.connection, provider, incoming, 30)
                self.assertEqual([row[2] for row in self.stored(provider)], [1, 1, 1])
                self.assertEqual([row[0] for row in self.stored(provider)], [row['_item_id'] for row in cached])

    def test_edits_beyond_the_body_excerpt_reopen_the_note(self):
        for provider in PROVIDERS:
            payload = archive(provider, 1).replace(b'OWN_0_END', b'LONG_BODY ' * 100 + b'OLD_TAIL')
            with self.subTest(provider=provider), mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
                old = feed_sources.parse_index(provider, payload)
                changed = feed_sources.parse_index(provider, payload.replace(b'OLD_TAIL', b'NEW_TAIL'))
                self.assertEqual(old[0]['body'], changed[0]['body'])
                self.seed_read(provider, old)
                dashboard.cache_items(self.connection, provider, changed, 30)
                self.assertEqual(self.stored(provider)[0][2], 0)

    def test_edits_beyond_title_shortening_reopen_the_note(self):
        for provider in PROVIDERS:
            payload = archive(provider, 1).replace(b'NOTE 0', b'N' * 190 + b'OLD_TITLE_TAIL')
            with self.subTest(provider=provider), mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24):
                old = feed_sources.parse_index(provider, payload)
                changed = feed_sources.parse_index(provider, payload.replace(b'OLD_TITLE_TAIL', b'NEW_TITLE_TAIL'))
                self.assertEqual(old[0]['title'], changed[0]['title'])
                self.seed_read(provider, old)
                dashboard.cache_items(self.connection, provider, changed, 30)
                self.assertEqual(self.stored(provider)[0][2], 0)

    def test_legacy_notes_adopt_the_first_full_fingerprint_without_a_blanket_unread_reset(self):
        for provider in PROVIDERS:
            legacy = notes(provider)
            for row in legacy:
                row.pop('_note_digest')
            self.seed_read(provider, legacy)
            with self.subTest(provider=provider):
                dashboard.cache_items(self.connection, provider, notes(provider), 30)
                self.assertEqual([row[2] for row in self.stored(provider)], [1, 1, 1])
                dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
                self.assertEqual([row[2] for row in self.stored(provider)], [0, 1, 1])

    def test_a_visible_change_on_the_first_legacy_refresh_is_not_lost(self):
        for provider in PROVIDERS:
            legacy = notes(provider)
            for row in legacy:
                row.pop('_note_digest')
            self.seed_read(provider, legacy)
            with self.subTest(provider=provider):
                dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
                self.assertEqual([row[2] for row in self.stored(provider)], [0, 1, 1])

    def test_prepared_commit_rechecks_read_state_without_python_parsing_or_loading_bodies(self):
        for provider in PROVIDERS:
            self.seed_read(provider)
            prepared = dashboard.prepare_cache_items(provider, notes(provider, edit=True))
            with self.subTest(provider=provider), \
                    mock.patch.object(dashboard.json, 'loads', side_effect=AssertionError('JSON on input loop')), \
                    mock.patch.object(dashboard.json, 'dumps', side_effect=AssertionError('JSON on input loop')), \
                    mock.patch.object(BodyStore, 'read', side_effect=AssertionError('body loaded')):
                dashboard.cache_items(self.connection, provider, prepared, 30)
            self.assertEqual([row[2] for row in self.stored(provider)], [0, 1, 1])

    def test_rss_and_untrusted_note_fingerprints_keep_existing_read_semantics(self):
        cases = [('feed', 'f' * 64), ('release-note', 'not-a-digest'), ('release-note', None), ('release-note', 'F' * 64)]
        for index, (kind, digest) in enumerate(cases):
            identity = f'ordinary-{index}'
            old = {'id':'fixed','title':'Ordinary','body':'OLD_BODY','url':'https://fixture.invalid/post',
                   '_kind':kind,'_note_digest':digest}
            self.seed_read(identity, [old])
            with self.subTest(kind=kind, digest=digest):
                dashboard.cache_items(self.connection, identity, [{**old, 'body':'NEW_BODY'}], 30)
                self.assertEqual(self.stored(identity)[0][2], 1)

    def test_failed_import_rolls_back_content_read_state_and_source_provenance(self):
        provider = 'gemini-api'
        self.seed_read(provider)
        before = self.stored(provider), self.connection.execute('SELECT * FROM source_state').fetchall()
        self.connection.execute("CREATE TRIGGER reject_changed_state BEFORE INSERT ON source_state "
                                "BEGIN SELECT RAISE(ABORT,'controlled state failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'controlled state failure'):
            dashboard.cache_items(self.connection, provider, dashboard.prepare_cache_items(provider, notes(provider, edit=True)), 30)
        self.assertEqual((self.stored(provider), self.connection.execute('SELECT * FROM source_state').fetchall()), before)

    def test_reading_the_previous_fingerprint_cannot_mark_new_content_read(self):
        for provider in PROVIDERS:
            old = self.seed_read(provider)[0]
            old['_read'] = '0'
            dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
            before = copy.deepcopy(old), self.stored(provider)
            with self.subTest(provider=provider):
                self.assertIs(dashboard.set_item_flag(self.connection, provider, old, 'read', True), False)
                self.assertEqual((old, self.stored(provider)), before)
                current = dashboard.cached_items(self.connection, provider)[0]
                self.assertIs(dashboard.set_item_flag(self.connection, provider, current, 'read', True), True)
                self.assertEqual(self.stored(provider)[0][2], 1)

    def test_legacy_stale_body_references_are_rejected_without_loading_the_changed_body(self):
        for provider in PROVIDERS:
            legacy = notes(provider)
            for row in legacy:
                row.pop('_note_digest')
            dashboard.cache_items(self.connection, provider, legacy, 30)
            with self.subTest(provider=provider), contextlib.closing(BodyStore(self.connection)) as bodies:
                old = dashboard.cached_items(self.connection, provider, body_store=bodies)[0]
                dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
                before = self.stored(provider)
                with mock.patch.object(bodies, 'read', side_effect=AssertionError('stale body loaded')):
                    self.assertIs(dashboard.set_item_flag(self.connection, provider, old, 'read', True), False)
                self.assertEqual(self.stored(provider), before)

    def test_a_stale_group_receipt_rolls_back_every_member_and_leaves_local_flags_alone(self):
        provider = 'gemini-api'
        dashboard.cache_items(self.connection, provider, notes(provider), 30)
        old = dashboard.cached_items(self.connection, provider)[0]
        other = {'id':'other','title':'Other source','body':'OTHER_OWN_END'}
        dashboard.cache_items(self.connection, 'other', [other], 30)
        other = dashboard.cached_items(self.connection, 'other')[0]
        group = {**other, '_group_items':[other, old]}
        dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
        before = copy.deepcopy(group), self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        self.assertIs(dashboard.set_item_flag(self.connection, provider, group, 'read', True), False)
        self.assertEqual((group, self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()), before)

    def test_stale_read_receipts_do_not_compact_unread_navigation(self):
        provider = 'gemini-api'
        dashboard.cache_items(self.connection, provider, notes(provider), 30)
        old = dashboard.cached_items(self.connection, provider)[0]
        dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
        self.assertEqual(dashboard.mark_item_read_on_leave(self.connection, {'id':provider,'view':'unread'}, old, 0, 1), 1)
        self.assertEqual(self.stored(provider)[0][2], 0)

    def test_changed_notes_reenter_unread_with_correct_warm_badges_and_their_own_body(self):
        provider = 'gemini-api'
        rows = [source(provider), {'id':'other','type':'rss','title':'Other'}]
        self.seed_read(provider)
        dashboard.cache_items(self.connection, 'other', [{'id':str(i),'title':f'Other {i}'} for i in range(20)], 30)
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, rows, bodies)) as store:
            self.assertFalse(any(row['_source_id'] == provider for row in store.rows(view='unread')))
            store.counts()
            prepared = dashboard.prepare_cache_items(provider, notes(provider, edit=True))
            snapshot = store.source_snapshot(provider, prepared)
            self.assertIsNotNone(snapshot)
            dashboard.cache_items(self.connection, provider, prepared, 30)
            store.source_changed(snapshot)
            self.assertEqual(store.counts(), store._count_values())
            unread = [row for row in store.rows(view='unread') if row['_source_id'] == provider]
            self.assertEqual(len(unread), 1)
            self.assertIn('NEW_MODEL_RELEASE_END', item_body(unread[0]))
            reader, window = dashboard.ReaderLayout(), GridWindow(180, 28)
            row = {**rows[0], '_items':store.rows(source_id=provider)}
            try:
                with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(window, [row], 0, unread, 0, 0, 'Release content changed; unread again',
                                   'preview', 'post', [], reader_action=1, reader_layout=reader)
                reader_text = '\n'.join(window.line(i)[dashboard.pane_layout(180)[1] + 1:] for i in range(3, 26))
                self.assertIn('NEW_MODEL_RELEASE_END', reader_text)
                self.assertNotIn('OWN_1_END', reader_text)
            finally:
                reader.clear()

    def test_stale_receipts_detect_tail_changes_even_when_displayed_bodies_are_identical(self):
        for provider in PROVIDERS:
            payload = archive(provider, 1).replace(b'OWN_0_END', b'LONG_BODY ' * 100 + b'OLD_TAIL')
            with self.subTest(provider=provider), mock.patch.object(release_sources, 'MAX_NOTE_CHARS', 24), \
                    contextlib.closing(BodyStore(self.connection)) as bodies:
                old, changed = (feed_sources.parse_index(provider, data) for data in
                                (payload, payload.replace(b'OLD_TAIL', b'NEW_TAIL')))
                dashboard.cache_items(self.connection, provider, old, 30)
                displayed = dashboard.cached_items(self.connection, provider, body_store=bodies)[0]
                dashboard.cache_items(self.connection, provider, changed, 30)
                self.assertEqual(old[0]['body'], changed[0]['body'])
                with mock.patch.object(bodies, 'read', side_effect=AssertionError('body loaded')):
                    self.assertIs(dashboard.set_item_flag(self.connection, provider, displayed, 'read', True), False)
                self.assertEqual(self.stored(provider)[0][2], 0)

    def test_current_save_hide_and_manual_unread_actions_still_apply_to_the_fixed_entry(self):
        provider = 'gemini-api'
        old = self.seed_read(provider)[0]
        dashboard.cache_items(self.connection, provider, notes(provider, edit=True), 30)
        for flag in ('saved', 'hidden'):
            self.assertIs(dashboard.set_item_flag(self.connection, provider, old, flag, True), True)
        self.assertIs(dashboard.set_item_flag(self.connection, provider, old, 'read', False), True)
        self.assertEqual(self.stored(provider)[0][2:5], (0, 1, 1))

    def test_a_full_refresh_repairs_corrupt_original_json_instead_of_stalling_on_its_fingerprint(self):
        provider = 'gemini-api'
        self.seed_read(provider)
        with self.connection:
            self.connection.execute("UPDATE items SET data='{broken',saved=1,hidden=1 WHERE source_id=? AND position=0", (provider,))
        dashboard.cache_items(self.connection, provider, dashboard.prepare_cache_items(provider, notes(provider)), 30)
        stored = self.stored(provider)
        self.assertEqual(stored[0][2:5], (0, 1, 1))
        self.assertEqual(json.loads(stored[0][1]), notes(provider)[0])

    def test_small_note_refresh_does_not_load_or_rewrite_the_protected_archive(self):
        provider = 'gemini-api'
        self.seed_read(provider)
        dashboard.cache_items(self.connection, 'other', [{'id':str(i),'title':f'Protected {i}'} for i in range(2048)], 30)
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='other'")
        before = self.connection.execute("SELECT * FROM items WHERE source_id='other' ORDER BY item_id").fetchall()
        prepared = dashboard.prepare_cache_items(provider, notes(provider, edit=True))
        statements, changes = [], self.connection.total_changes
        self.connection.set_trace_callback(statements.append)
        try:
            with mock.patch.object(dashboard, 'cached_items', side_effect=AssertionError('archive loaded')), \
                    mock.patch.object(BodyStore, 'read', side_effect=AssertionError('body loaded')), \
                    mock.patch.object(dashboard.json, 'loads', side_effect=AssertionError('JSON on input loop')), \
                    mock.patch.object(dashboard.json, 'dumps', side_effect=AssertionError('JSON on input loop')):
                dashboard.cache_items(self.connection, provider, prepared, 30)
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(self.connection.total_changes - changes, len(prepared) + 2)
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE source_id='other' ORDER BY item_id").fetchall(), before)
        self.assertFalse(any(sql.lstrip().upper().startswith('SELECT ') and 'DATA' in sql.upper() for sql in statements))
        self.assertEqual([row[2] for row in self.stored(provider)], [0, 1, 1])

    def test_invalid_or_old_derived_fingerprints_fall_back_to_the_original_record(self):
        for invalid in ('missing', 'corrupt', 'old-version'):
            with self.subTest(invalid=invalid), contextlib.closing(dashboard.open_cache(':memory:')) as connection:
                provider, incoming = 'gemini-api', notes('gemini-api')
                dashboard.cache_items(connection, provider, incoming, 30)
                selected = dashboard.cached_items(connection, provider)[0]
                dashboard.set_item_flag(connection, provider, selected, 'read', True)
                with connection:
                    if invalid == 'missing':
                        connection.execute('UPDATE items SET summary=NULL,summary_version=0 WHERE item_id=?', (selected['_item_id'],))
                    elif invalid == 'corrupt':
                        connection.execute("UPDATE items SET summary='{bad' WHERE item_id=?", (selected['_item_id'],))
                    else:
                        old_summary = connection.execute('SELECT summary FROM items WHERE item_id=?', (selected['_item_id'],)).fetchone()[0]
                        connection.execute("UPDATE items SET data=json_set(data,'$._note_digest',?) WHERE item_id=?",
                                           ('d' * 64, selected['_item_id']))
                        connection.execute('UPDATE items SET summary=?,summary_version=?,queue_version=1 WHERE item_id=?',
                                           (old_summary, dashboard.ITEM_SUMMARY_VERSION, selected['_item_id']))
                dashboard.cache_items(connection, provider, dashboard.prepare_cache_items(provider, incoming), 30)
                row = connection.execute('SELECT read,data,summary,summary_version,queue_version FROM items WHERE item_id=?',
                                         (selected['_item_id'],)).fetchone()
                self.assertEqual(row[0], int(invalid != 'old-version'))
                self.assertEqual(json.loads(row[1]), incoming[0])
                # The existing older-writer invalidation trigger may discard
                # an identical-but-stale summary. Exercise the same repair
                # used when a queue session opens; originals/flags stay intact.
                original = connection.execute('SELECT data,read,saved,hidden FROM items WHERE item_id=?',
                                              (selected['_item_id'],)).fetchone()
                dashboard.ensure_item_summaries(connection, provider)
                self.assertEqual(connection.execute('SELECT data,read,saved,hidden FROM items WHERE item_id=?',
                                                    (selected['_item_id'],)).fetchone(), original)
                row = connection.execute('SELECT read,data,summary,summary_version,queue_version FROM items WHERE item_id=?',
                                         (selected['_item_id'],)).fetchone()
                self.assertEqual(json.loads(row[2])['_note_digest'], incoming[0]['_note_digest'])
                self.assertEqual(row[3:], (dashboard.ITEM_SUMMARY_VERSION, dashboard.queue_store.PROJECTION_VERSION))

    def test_current_note_import_compares_compact_fingerprints_without_sql_json_body_reads(self):
        provider = 'gemini-api'
        old, changed = notes(provider), notes(provider, edit=True)
        for rows in (old, changed):
            for row in rows:
                row['body'] += '\n' + 'Diagnostic displayed context. ' * 275
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, provider, old, 30)
            with connection:
                connection.execute('UPDATE items SET read=1')
            originals = {row[0] for row in connection.execute('SELECT data FROM items')}
            prepared, calls = dashboard.prepare_cache_items(provider, changed), []

            def parse(payload):
                self.assertNotIn(payload, originals, 'original body JSON evaluated during the import')
                calls.append(len(payload or ''))
                return json.loads(payload)

            def valid(payload):
                try:
                    parse(payload)
                    return 1
                except (ValueError, TypeError):
                    return 0

            connection.create_function('json_valid', 1, valid)
            connection.create_function('json_extract', 2, lambda payload, path: parse(payload).get(path.removeprefix('$.')))
            dashboard.cache_items(connection, provider, prepared, 30)
            self.assertGreaterEqual(len(calls), len(prepared))
            self.assertLess(max(calls), 2000)
            self.assertEqual([row[0] for row in connection.execute('SELECT read FROM items ORDER BY position')], [0, 1, 1])


if __name__ == '__main__':
    unittest.main()
