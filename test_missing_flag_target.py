"""A row disappearing after draw cannot produce a successful UI flag action."""
from collections import deque
from contextlib import closing, ExitStack
import curses
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow, TODAY_FIXTURE_DAY


ERROR='Item changed or disappeared. Reselect it and retry.'


class MissingFlagTargetTests(unittest.TestCase):
    def exercise(self,*,paged,action='s',width=180,captures=None):
        source={'id':'owned','title':'Owned source','type':'rss','url':'https://fixture.invalid/feed'}
        keys=deque([ord(action),ord('q')])
        owners=[]
        receipts=[]
        frames=[]
        real_worker=dashboard.BackgroundWorker
        real_flag=dashboard.set_item_flag
        def worker(*args,**kwargs):
            owner=real_worker(*args,**kwargs)
            owners.append(owner)
            return owner
        def flag(*args,**kwargs):
            item=args[2]
            result=real_flag(*args,**kwargs)
            receipts.append((result,item.get('_read'),item.get('_saved'),item.get('_hidden')))
            return result

        class Window(GridWindow):
            def timeout(self,value):pass
            def keypad(self,value):pass
            def clearok(self,value):pass
            def refresh(self):
                frames.append([row.copy() for row in self.cells])
            def getch(self):
                if not keys:raise AssertionError('owned action flow did not exit')
                key=keys.popleft()
                if key==ord(action):
                    # Actual deletion after the user-visible frame, not a
                    # mocked rejection or a replacement selected by refresh.
                    with peer:peer.execute('DELETE FROM items').close()
                return key

        with tempfile.TemporaryDirectory(prefix='signal-dash-owned-action-') as directory, \
             closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as connection, \
             closing(sqlite3.connect(Path(directory)/'owned.sqlite3')) as peer, \
             closing(BodyStore(connection)) as bodies, ExitStack() as stack:
            dashboard.cache_items(connection,'owned',[{'title':'Owned target','body':'OWN_COMPLETE_END',
                'url':'https://fixture.invalid/item','published':TODAY_FIXTURE_DAY}],30)
            sources=[source]
            queues=stack.enter_context(closing(dashboard.make_queue_store(connection,sources,bodies))) if paged else None
            source['_items']=queues.rows(source_id='owned',raw=True) if queues else dashboard.cached_items(connection,'owned')
            if queues:source['_display_items']=queues.rows(source_id='owned')
            dashboard.add_combined_views(sources,queues)
            schedule=mock.Mock()
            schedule.submit_due.return_value=0
            schedule.wait_ms.return_value=100
            for name,value in (('BackgroundWorker',worker),('set_item_flag',flag),('InlineImage',mock.Mock()),
                    ('clear_terminal_graphics',lambda:None),('RefreshSchedule',lambda _:schedule),
                    ('fetch_url',mock.Mock(side_effect=AssertionError('no network')))):
                stack.enter_context(mock.patch.object(dashboard,name,value))
            for name in ('ACS_HLINE','ACS_VLINE'):
                stack.enter_context(mock.patch.object(curses,name,0,create=True))
            try:dashboard._run_ui(Window(width,24),sources,connection,'Owned missing-target flow',bodies,queues)
            finally:
                for owner in owners:
                    owner.close()
                    for thread in owner.threads:thread.join(2)
                dashboard.clear_content_caches()
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],0)
            self.assertEqual(receipts,[(False,'0','0','0')])
            self.assertTrue(all(owner.closed and not owner.pending and not any(t.is_alive() for t in owner.threads) for owner in owners))
        status_lines=[''.join(character for character,_ in frame[-2]) for frame in frames]
        self.assertTrue(any(ERROR in line for line in status_lines),status_lines)
        self.assertFalse(any('Saved.' in line or 'Marked read.' in line or 'Hidden ·' in line for line in status_lines))
        if captures is not None:captures.extend(frames)
        return frames

    def test_error_is_rendered_for_each_flag_on_paged_and_materialized_queues(self):
        for paged in (False,True):
            for action in ('m','s','x'):
                with self.subTest(paged=paged,action=action):self.exercise(paged=paged,action=action)

    def test_recovery_message_fits_supported_terminal_widths(self):
        for width in (96,120,180):
            with self.subTest(width=width):self.exercise(paged=True,width=width)

    def test_rejected_auto_read_is_not_published_from_a_rolled_back_change_counter(self):
        keys=deque([curses.KEY_RIGHT,curses.KEY_DOWN,ord('q')])
        receipts=[]
        status_lines=[]
        owners=[]
        real_worker=dashboard.BackgroundWorker
        real_publish=dashboard.queue_search.QueueSearch.flags_changed
        def worker(*args,**kwargs):
            owner=real_worker(*args,**kwargs)
            owners.append(owner)
            return owner
        def publish(owner,item,flag,value):
            receipts.append((flag,value))
            return real_publish(owner,item,flag,value)
        class Window(GridWindow):
            def timeout(self,value):pass
            def keypad(self,value):pass
            def clearok(self,value):pass
            def getch(self):return keys.popleft()
            def refresh(self):status_lines.append(self.line(22))
        with tempfile.TemporaryDirectory(prefix='signal-dash-auto-reject-') as directory, \
             closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as connection, \
             closing(BodyStore(connection)) as bodies, ExitStack() as stack:
            sources=[{'id':name,'title':name,'type':'rss','url':'https://fixture.invalid/'+name} for name in ('a','b')]
            dashboard.cache_items(connection,'a',[
                {'title':'First','body':'OWN_FIRST','url':'https://fixture.invalid/shared','published':TODAY_FIXTURE_DAY},
                {'title':'Second','body':'OWN_SECOND','url':'https://fixture.invalid/second','published':TODAY_FIXTURE_DAY}],30)
            dashboard.cache_items(connection,'b',[{'title':'Peer','body':'OWN_PEER','url':'https://fixture.invalid/shared',
                                                    'published':TODAY_FIXTURE_DAY}],30)
            connection.execute('''CREATE TEMP TRIGGER ignore_peer BEFORE UPDATE OF read ON items
                WHEN NEW.source_id='b' BEGIN SELECT RAISE(IGNORE); END''').close()
            queues=stack.enter_context(closing(dashboard.make_queue_store(connection,sources,bodies)))
            for source in sources:
                source['_items']=queues.rows(source_id=source['id'],raw=True)
                source['_display_items']=queues.rows(source_id=source['id'])
            dashboard.add_combined_views(sources,queues)
            schedule=mock.Mock()
            schedule.submit_due.return_value=0
            schedule.wait_ms.return_value=100
            for name,value in (('BackgroundWorker',worker),('InlineImage',mock.Mock()),
                    ('clear_terminal_graphics',lambda:None),('RefreshSchedule',lambda _:schedule),
                    ('fetch_url',mock.Mock(side_effect=AssertionError('no network')))):
                stack.enter_context(mock.patch.object(dashboard,name,value))
            stack.enter_context(mock.patch.object(dashboard.queue_search.QueueSearch,'flags_changed',publish))
            for name in ('ACS_HLINE','ACS_VLINE'):
                stack.enter_context(mock.patch.object(curses,name,0,create=True))
            before=connection.total_changes
            try:dashboard._run_ui(Window(180,24),sources,connection,'Owned rejected auto-read',bodies,queues)
            finally:
                for owner in owners:
                    owner.close()
                    for thread in owner.threads:thread.join(2)
                dashboard.clear_content_caches()
            self.assertGreater(connection.total_changes,before,'fixture must exercise a rolled-back update')
            self.assertEqual(connection.execute('SELECT read FROM items').fetchall(),[(0,),(0,),(0,)])
            self.assertFalse(receipts,'a rejected read must not remove an unread search match')
            self.assertEqual(queues.counts(),queues._count_values())
            self.assertEqual(len(queues.rows(view='unread')),2)
            self.assertTrue(all(owner.closed and not owner.pending and not any(t.is_alive() for t in owner.threads) for owner in owners))
        self.assertTrue(any(ERROR in line for line in status_lines),status_lines)


if __name__=='__main__':unittest.main()
