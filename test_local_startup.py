"""Local config refresh at cached startup; no media, private config or network."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
from item_store import item_body


def source(video='old-clip.mp4', body='OLD_LOCAL_BODY'):
    return {'id':'local','title':'Local media','type':'local','video':video,'body':body}


class LocalStartupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-local-startup-')
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(dashboard.clear_content_caches)
        self.cache = Path(self.directory.name)/'cache.sqlite3'

    def seed(self, old, flags=()):
        with contextlib.closing(dashboard.open_cache(self.cache)) as cache:
            dashboard.commit_source_refresh(cache,old,dashboard.SourceRefresh(dashboard.source_items(old)))
            row = dashboard.cached_items(cache,old['id'])[0]
            for flag in flags:
                dashboard.set_item_flag(cache,old['id'],row,flag,True)
            return row['_item_id']

    def launch(self, sources):
        captured = {}

        def inspect(function, sources, cache, status, bodies, queues, checkpoints, sidebar, restart_notice=None, writes=None):
            self.assertIs(function,dashboard.run_ui)
            local = next(row for row in sources if row['id']=='local')
            rows = dashboard.cached_items(cache,'local',body_store=bodies)
            captured['items'] = [{**row,'body':item_body(row)} for row in rows]
            captured['stored'] = [(identity,json.loads(data),read,saved,hidden) for identity,data,read,saved,hidden in
                cache.execute("SELECT item_id,data,read,saved,hidden FROM items WHERE source_id='local' ORDER BY position")]
            captured['error'] = local.get('_error','')
            captured['volatile_error'] = local.get('_error_not_saved','')
            captured['needs_refresh'] = local.get('_needs_refresh','')
            captured['status'] = status

        with mock.patch.object(dashboard.curses,'wrapper',side_effect=inspect), \
             mock.patch.object(dashboard,'source_items',wraps=dashboard.source_items) as make, \
             mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network at startup')), \
             mock.patch.object(dashboard,'materialize_image',side_effect=AssertionError('media at startup')), \
             mock.patch.object(dashboard,'load_gmail',side_effect=AssertionError('mail at startup')):
            dashboard.run_cached_ui(sources,self.cache)
        expected = ['local'] if any(row['type'] == 'local' and not dashboard.source_groups.paused(row) for row in sources) else []
        self.assertEqual([call.args[0]['type'] for call in make.call_args_list], expected)
        return captured

    def test_moved_path_replaces_stale_unsaved_local_record_before_ui_opens(self):
        old = source()
        self.seed(old)
        current = source(video='moved/clip.mp4',body='CURRENT_LOCAL_BODY')
        result = self.launch([current])
        self.assertEqual(len(result['stored']),1)
        self.assertEqual(result['items'][0]['video'],current['video'])
        self.assertEqual(result['items'][0]['body'],current['body'])
        self.assertFalse(result['needs_refresh'])

    def test_same_item_body_updates_without_resetting_read_saved_or_hidden(self):
        for flags in (('read',),('read','saved'),('read','saved','hidden')):
            with self.subTest(flags=flags):
                identity = self.seed(source(),flags)
                result = self.launch([source(body='CURRENT_LOCAL_BODY')])
                self.assertEqual(len(result['stored']),1)
                row = result['stored'][0]
                self.assertEqual(row[0],identity)
                self.assertEqual(row[1]['body'],'CURRENT_LOCAL_BODY')
                self.assertEqual(row[2:],tuple(int(flag in flags) for flag in ('read','saved','hidden')))

    def test_moved_path_keeps_saved_old_record_and_puts_current_record_first(self):
        identity = self.seed(source(),('read','saved'))
        result = self.launch([source(video='moved/clip.mp4')])
        self.assertEqual(len(result['stored']),2)
        self.assertEqual(result['items'][0]['video'],'moved/clip.mp4')
        previous = next(row for row in result['stored'] if row[0]==identity)
        self.assertEqual(previous[1]['video'],'old-clip.mp4')
        self.assertEqual(previous[2:],(1,1,0))

    def test_cold_local_cache_is_ready_without_scheduling_a_second_import(self):
        result = self.launch([source()])
        self.assertEqual(len(result['items']),1)
        self.assertFalse(result['needs_refresh'])
        self.assertFalse(result['error'])

    def test_paused_local_source_does_not_replace_cached_body_or_media_at_startup(self):
        identity = self.seed(source(), ('read', 'saved'))
        current = {**source(video='new-clip.mp4', body='NOT_IMPORTED'), 'paused': 'True'}
        result = self.launch([current])
        self.assertEqual(len(result['stored']), 1)
        row = result['stored'][0]
        self.assertEqual((row[0], row[1]['video'], row[1]['body']),
                         (identity, 'old-clip.mp4', 'OLD_LOCAL_BODY'))
        self.assertEqual(row[2:], (1, 1, 0))

    def test_remote_cached_source_is_not_synchronously_fetched_or_rewritten(self):
        self.seed(source())
        remote = {'id':'remote','title':'Remote','type':'rss','url':'https://fixture.invalid/feed'}
        with contextlib.closing(dashboard.open_cache(self.cache)) as cache:
            dashboard.cache_items(cache,'remote',[{'title':'REMOTE','body':'REMOTE_OWN_BODY','_kind':'feed'}])
            before = cache.execute("SELECT * FROM items WHERE source_id='remote'").fetchall()
        self.launch([source(),remote])
        with contextlib.closing(dashboard.open_cache(self.cache)) as cache:
            self.assertEqual(cache.execute("SELECT * FROM items WHERE source_id='remote'").fetchall(),before)

    def test_failed_local_commit_keeps_cached_content_flags_and_visible_error(self):
        identity = self.seed(source(),('read','saved'))
        with contextlib.closing(dashboard.open_cache(self.cache)) as cache:
            with cache:
                cache.execute("CREATE TRIGGER local_failure BEFORE INSERT ON items WHEN NEW.source_id='local' "
                              "BEGIN SELECT RAISE(ABORT,'owned failure'); END")
        result = self.launch([source(body='NOT_COMMITTED')])
        self.assertEqual(result['stored'][0][0],identity)
        self.assertEqual(result['stored'][0][1]['body'],'OLD_LOCAL_BODY')
        self.assertEqual(result['stored'][0][2:],(1,1,0))
        self.assertTrue(result['error'])
        self.assertIn('unavailable',result['status'])

    def test_error_state_write_failure_keeps_a_volatile_warning_instead_of_crashing(self):
        identity = self.seed(source(),('read','saved'))
        with contextlib.closing(dashboard.open_cache(self.cache)) as cache:
            with cache:
                cache.execute("CREATE TRIGGER local_failure BEFORE INSERT ON items WHEN NEW.source_id='local' "
                              "BEGIN SELECT RAISE(ABORT,'owned failure'); END")
                cache.execute("CREATE TRIGGER state_failure BEFORE INSERT ON source_state WHEN NEW.source_id='local' "
                              "BEGIN SELECT RAISE(ABORT,'owned state failure'); END")
        result = self.launch([source(body='NOT_COMMITTED')])
        self.assertEqual(result['stored'][0][0],identity)
        self.assertEqual(result['stored'][0][1]['body'],'OLD_LOCAL_BODY')
        self.assertEqual(result['stored'][0][2:],(1,1,0))
        self.assertTrue(result['error'])
        self.assertEqual(result['volatile_error'],'1')
        self.assertIn('unavailable',result['status'])


if __name__=='__main__':
    unittest.main()
