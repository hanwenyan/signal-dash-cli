"""Writer changes must preserve isolation, flags, receipts and visible counts.

These are owned two-connection contracts, not terminal latency assertions.
They deliberately cover rollback-journal compatibility as well as fixed WAL.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import dashboard
from item_store import BodyStore,item_body


class CacheWriteCoordinationTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix='signal-dash-write-contract-')
        self.addCleanup(directory.cleanup)
        path=Path(directory.name)/'owned.sqlite3'
        self.connection=dashboard.open_cache(path)
        self.addCleanup(self.connection.close)
        self.peer=sqlite3.connect(path)
        self.addCleanup(self.peer.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.connection.execute('PRAGMA busy_timeout=0')
        self.peer.execute('PRAGMA busy_timeout=0')
        self.old={'title':'Alpha','url':'https://fixture.invalid/a','body':'OWN_OLD_COMPLETE'}
        dashboard.cache_items(self.connection,'a',[self.old],30)

    def raw(self):
        return self.connection.execute('SELECT read,saved,hidden,json_extract(data,\'$.body\') FROM items WHERE source_id=?',('a',)).fetchone()

    def test_source_writer_does_not_block_read_visibility_but_serializes_flag_writes(self):
        displayed=dashboard.cached_items(self.connection,'a')[0]
        self.peer.execute('BEGIN IMMEDIATE')
        self.peer.execute('UPDATE items SET data=json_set(data,\'$.body\',\'OWN_NEW_COMPLETE\') WHERE source_id=?',('a',))
        self.assertEqual(self.raw(),(0,0,0,'OWN_OLD_COMPLETE'))
        with self.assertRaises(sqlite3.OperationalError):
            dashboard.set_item_flag(self.connection,'a',displayed,'saved',True)
        self.assertEqual(self.raw(),(0,0,0,'OWN_OLD_COMPLETE'))
        self.peer.commit()
        self.assertTrue(dashboard.set_item_flag(self.connection,'a',displayed,'saved',True))
        self.assertEqual(self.raw(),(0,1,0,'OWN_NEW_COMPLETE'))

    def test_read_snapshot_and_journal_fallback_never_expose_partial_source_content(self):
        incoming=[{**self.old,'body':'OWN_NEW_COMPLETE'}]
        self.connection.execute('BEGIN')
        self.assertEqual(self.raw(),(0,0,0,'OWN_OLD_COMPLETE'))
        mode=self.connection.execute('PRAGMA journal_mode').fetchone()[0]
        if mode=='wal':
            dashboard.cache_items(self.peer,'a',incoming,30)
            self.assertEqual(self.raw(),(0,0,0,'OWN_OLD_COMPLETE'))
            self.connection.commit()
        else:
            with self.assertRaises(sqlite3.OperationalError):dashboard.cache_items(self.peer,'a',incoming,30)
            self.assertEqual(self.raw(),(0,0,0,'OWN_OLD_COMPLETE'))
            self.connection.commit()
            dashboard.cache_items(self.peer,'a',incoming,30)
        self.assertEqual(self.raw(),(0,0,0,'OWN_NEW_COMPLETE'))

    def test_failed_cross_connection_import_rolls_back_originals_metadata_and_flags(self):
        displayed=dashboard.cached_items(self.connection,'a')[0]
        for flag in ('read','saved'):dashboard.set_item_flag(self.connection,'a',displayed,flag,True)
        before=self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        state=self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()
        self.peer.execute('''CREATE TRIGGER reject_owned BEFORE INSERT ON items
            WHEN NEW.source_id='a' AND json_extract(NEW.data,'$.title')='Reject'
            BEGIN SELECT RAISE(ABORT,'owned rejection');END''')
        incoming=[{**self.old,'body':'OWN_CHANGED_BEFORE_REJECTION'},
                  {'title':'Reject','url':'https://fixture.invalid/reject','body':'OWN_REJECTED'}]
        with self.assertRaises(sqlite3.IntegrityError):dashboard.cache_items(self.peer,'a',incoming,30)
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall(),state)

    def test_old_read_receipt_cannot_acknowledge_a_revision_committed_elsewhere(self):
        def note(body):
            return {'id':'owned:note','_kind':'release-note','title':'Owned release',
                    'url':'https://fixture.invalid/notes#owned','body':body,
                    '_note_digest':hashlib.sha256(body.encode()).hexdigest()}
        dashboard.cache_items(self.connection,'notes',[note('OWN_OLD_NOTE')],30)
        displayed=dashboard.cached_items(self.connection,'notes')[0]
        for flag in ('read','saved','hidden'):dashboard.set_item_flag(self.connection,'notes',displayed,flag,True)
        dashboard.cache_items(self.peer,'notes',[note('OWN_NEW_UNSEEN_NOTE')],30)
        self.assertFalse(dashboard.set_item_flag(self.connection,'notes',displayed,'read',True))
        self.assertEqual(self.connection.execute('SELECT read,saved,hidden FROM items WHERE source_id=?',('notes',)).fetchone(),(0,1,1))
        stored=json.loads(self.connection.execute('SELECT data FROM items WHERE source_id=?',('notes',)).fetchone()[0])
        self.assertEqual(stored['body'],'OWN_NEW_UNSEEN_NOTE')

    def test_complete_refresh_notification_reconciles_counts_and_full_own_bodies(self):
        sources=[{'id':'a','title':'A','type':'rss'},{'id':'b','title':'B','type':'rss'}]
        dashboard.cache_items(self.connection,'b',[{'title':f'Other {i}','url':f'https://fixture.invalid/b/{i}',
            'body':f'OWN_B_{i}'} for i in range(4)],30)
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection,sources,bodies)) as store:
            self.assertEqual(store.counts()[0]['a'],(1,1,1,0))
            self.assertEqual(item_body(store.rows(source_id='a')[0]),'OWN_OLD_COMPLETE')
            incoming=dashboard.prepare_cache_items('a',[{**self.old,'body':'OWN_A_NEW_COMPLETE'},
                {'title':'Beta','url':'https://fixture.invalid/beta','body':'OWN_BETA_COMPLETE'}])
            snapshot=store.source_snapshot('a',incoming)
            dashboard.cache_items(self.peer,'a',incoming,30)
            store.source_changed(snapshot)
            self.assertEqual(store.counts()[0]['a'],(2,2,2,0))
            self.assertEqual(store.counts(),store._count_values())
            rows=store.rows(source_id='a')
            self.assertEqual([row['title'] for row in rows],['Alpha','Beta'])
            self.assertEqual([item_body(row) for row in rows],['OWN_A_NEW_COMPLETE','OWN_BETA_COMPLETE'])


if __name__=='__main__':unittest.main()
