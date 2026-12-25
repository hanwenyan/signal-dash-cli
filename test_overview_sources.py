"""Browse-only sources stay readable without entering Today/Unread or their badges."""
import contextlib
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pickle
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import author_mutes
import cache_jobs
import dashboard
from item_store import BodyStore, item_body
import queue_handoff
import queue_store
import source_groups
from test_dashboard import GridWindow, TerminalHarness

NOW = 1791676800


def post(title, *, age=60, url='', author='', image=''):
    return {'title': title, 'body': title + '_OWN_BODY_END', 'url': url,
            'published': datetime.fromtimestamp(NOW-age, timezone.utc).isoformat(),
            'author': author, 'image': image}


class OverviewConfigTests(unittest.TestCase):
    def load(self, option=''):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.toml'
            path.write_text('[[sources]]\nid="reddit"\ntype="rss"\n'
                            'url="https://www.reddit.com/r/accelerate/.rss"\n' + option)
            return dashboard.load_sources(path)[0]

    def test_default_is_included_and_false_is_a_separate_retention_policy(self):
        self.assertEqual(self.load()['include_in_overview'], 'True')
        source = self.load('include_in_overview=false\n')
        self.assertEqual(source['include_in_overview'], 'False')
        self.assertTrue(dashboard.history_retains_unread(source))

    def test_setting_requires_a_toml_boolean(self):
        for value in ('0', '1', '"false"', '[]', '{}'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'include_in_overview.*boolean'):
                self.load('include_in_overview=' + value + '\n')

    def test_visibility_does_not_invalidate_http_identity_or_retained_unread(self):
        included, browse = self.load(), self.load('include_in_overview=false\n')
        self.assertEqual(dashboard.source_request_key(included), dashboard.source_request_key(browse))
        self.assertEqual(included['retain_unread'], browse['retain_unread'])

    def test_shared_catalog_only_opts_accelerate_out_and_no_network_is_needed(self):
        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        self.assertEqual([source['id'] for source in sources if not source_groups.overview_enabled(source)],
                         ['accelerate', 'boris-x', 'thariq-x', 'pete-x', 'mollick-x'])
        self.assertTrue(dashboard.history_retains_unread(next(source for source in sources if source['id']=='accelerate')))

    def test_handoff_policy_requires_an_immutable_boolean_and_distinguishes_scope(self):
        source = self.load('include_in_overview=false\n')
        policy = queue_store.policies([source], dashboard.filter_values)[0]
        self.assertIs(policy.overview, False)
        scope = queue_handoff.Scope((policy,), False, NOW-86400)
        self.assertEqual(pickle.loads(pickle.dumps(scope)), scope)
        self.assertFalse(scope.same_policy(replace(scope, settings=(replace(policy, overview=True),))))
        for value in ('False', 0, 1, [], None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'immutable'):
                queue_handoff.Scope((replace(policy, overview=value),), False, NOW-86400)

    def test_health_explains_source_scope_and_main_unread_does_not_claim_all_sources(self):
        browse = self.load('include_in_overview=false\n')
        body = dashboard.html_to_text(dashboard.source_health_item(browse, NOW)['body'])
        self.assertIn('Today / Unread: excluded; open this source to browse.', body)
        self.assertNotIn('Today / Unread: excluded', dashboard.html_to_text(dashboard.source_health_item(self.load(), NOW)['body']))
        self.assertEqual(source_groups.scope_label({'view':'unread'}), 'INCLUDED SOURCES')
        self.assertEqual(source_groups.scope_label({'view':'ai-updates'}), 'ALL UNREAD')


class OverviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.cache = dashboard.open_cache(':memory:')
        self.addCleanup(self.cache.close)
        self.bodies = BodyStore(self.cache)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id':'reddit','title':'r/accelerate','type':'rss','url':'https://www.reddit.com/r/accelerate/.rss',
             'group':'News','include_in_overview':'False','exclude_title_terms':'["meme"]'},
            {'id':'news','title':'News','type':'rss','group':'News'},
            {'id':'mail','title':'Mail','type':'gmail','group':''},
            {'id':'local','title':'Local','type':'local','group':''},
        ]
        datasets = {
            'reddit':[post('REDDIT_RECENT',image='https://fixture.invalid/image.png',author='u/repeat'),
                      post('REDDIT_SHARED',age=20,url='https://fixture.invalid/shared'),
                      post('REDDIT_OLD',age=4*86400),post('Saved meme',author='u/repeat'),
                      post('Hidden meme'),post('READ_REDDIT')],
            'news':[post('NEWS_SHARED',age=30,url='https://fixture.invalid/shared'),post('NEWS_RECENT'),
                    post('NEWS_OLD',age=4*86400),post('NEWS_BOUNDARY',age=86399)],
            'mail':[post('MAIL')], 'local':[post('LOCAL')],
        }
        for identity, rows in datasets.items(): dashboard.cache_items(self.cache, identity, rows)
        with self.cache:
            self.cache.execute("UPDATE items SET saved=1 WHERE source_id='reddit' AND position=3")
            self.cache.execute("UPDATE items SET read=1 WHERE source_id='reddit' AND position=5")
        self.store = dashboard.make_queue_store(self.cache, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def originals(self):
        return self.cache.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()

    def physical(self):
        sources = [{**source, '_items':dashboard.cached_items(self.cache, source['id'])} for source in self.sources]
        for source in sources: dashboard.apply_source_filters(source)
        return sources

    def oracle(self, view, include=None):
        # Independent source exclusion before the existing list oracle.
        sources = self.physical()
        if view in {'today','unread'}:
            sources = [source for source in sources if source['id']!='reddit']
        return dashboard.view_items(view, sources, now=self.store.cutoff+86400,
                                    include_filtered=self.store.include_filtered if include is None else include)

    def assert_views(self):
        for view in ('today','unread','saved','media','mail','topic:news'):
            expected, actual = self.oracle(view), self.store.rows(view=view)
            self.assertEqual([row['title'] for row in actual], [row['title'] for row in expected], view)
            badge = len(expected), sum(row.get('_read')!='1' for row in expected)
            self.assertEqual(self.store.counts()[1][view], badge, view)
        self.assertEqual(self.store.counts(), self.store._count_values())

    def warm(self):
        for mode in (False, True, False):
            self.store.set_include_filtered(mode)
            self.store.counts()

    def test_today_and_unread_exclude_browse_only_in_both_list_and_sql_without_mutation(self):
        before, changes = self.originals(), self.cache.total_changes
        for view in ('today','unread'):
            direct = dashboard.view_items(view, self.physical(), now=NOW)
            self.assertEqual([row['title'] for row in direct], [row['title'] for row in self.oracle(view)])
            self.assertTrue(all(row['_source_id']!='reddit' for row in self.store.rows(view=view)))
        self.assert_views()
        self.assertEqual(self.originals(), before)
        self.assertEqual(self.cache.total_changes, changes)

    def test_source_saved_topic_and_media_stay_available_with_their_own_bodies(self):
        self.assertEqual(len(self.store.rows(source_id='reddit')), 5)
        for view, title in (('saved','Saved meme'), ('media','REDDIT_RECENT'), ('topic:news','REDDIT_SHARED')):
            row = next(row for row in self.store.rows(view=view) if row['title']==title)
            self.assertEqual(item_body(row), title+'_OWN_BODY_END')
        self.assert_views()

    def test_included_sibling_is_not_globally_suppressed_or_borrowing_reddit_body(self):
        for view in ('today','unread'):
            row = next(row for row in self.store.rows(view=view) if row['title']=='NEWS_SHARED')
            self.assertEqual(row['_source_id'], 'news')
            self.assertEqual([member['_source_id'] for member in row.get('_group_items',[row])], ['news'])
            self.assertEqual(item_body(row), 'NEWS_SHARED_OWN_BODY_END')

    def test_filter_toggle_never_opts_a_source_back_into_overview(self):
        self.warm()
        for mode in (True, False, True):
            self.store.set_include_filtered(mode)
            self.assert_views()
            self.assertTrue(all(row['_source_id']!='reddit' for row in self.store.rows(view='unread')))
            self.assertEqual('Hidden meme' in [row['title'] for row in self.store.rows(source_id='reddit')], mode)
            self.assertIn('Saved meme', [row['title'] for row in self.store.rows(view='saved')])

    def test_physical_badges_remain_complete_and_counting_reads_no_content_or_bodies(self):
        expected = self.store.counts()
        self.assertEqual(expected[0]['reddit'], (6,5,4,1))
        self.store.invalidate()
        changes, statements = self.cache.total_changes, []
        def authorize(action, table, column, *_):
            return sqlite3.SQLITE_DENY if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'} else sqlite3.SQLITE_OK
        self.cache.set_authorizer(authorize)
        self.cache.set_trace_callback(statements.append)
        try:
            with mock.patch.object(self.bodies, 'read', side_effect=AssertionError('body read')):
                self.assertEqual(self.store.counts(), expected)
        finally:
            self.cache.set_authorizer(None)
            self.cache.set_trace_callback(None)
        self.assertEqual(len(statements), 1)
        self.assertEqual(self.cache.total_changes, changes)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_read_save_hide_deltas_keep_both_warm_badge_modes_correct(self):
        for identity in ('reddit','news'):
            for flag in ('read','saved','hidden'):
                with self.subTest(identity=identity, flag=flag):
                    self.warm()
                    row = self.store.rows(source_id=identity)[0]
                    snapshot = self.store.flag_snapshot(row)
                    dashboard.set_item_flag(self.cache, identity, row, flag, True)
                    self.store.flags_changed(snapshot, flag=flag)
                    for mode in (True,False):
                        self.store.set_include_filtered(mode)
                        self.assert_views()

    def test_source_refresh_deltas_preserve_overview_scope_and_alternate_mode_counts(self):
        for identity in ('reddit','news'):
            self.warm()
            prepared = dashboard.prepare_cache_items(identity,[post(identity+'_NEW'),post(identity+'_SHARED',url='https://fixture.invalid/newshared')])
            snapshot = self.store.source_snapshot(identity, prepared)
            dashboard.cache_items(self.cache, identity, prepared)
            self.store.source_changed(snapshot)
            for mode in (True,False):
                self.store.set_include_filtered(mode)
                self.assert_views()

    def test_author_changes_preserve_scope_and_overview_change_cannot_use_author_only_delta(self):
        self.warm()
        snapshot = self.store.author_snapshot('reddit', 'repeat')
        author_mutes.set_muted(self.cache, self.sources[0], 'repeat', True)
        self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
        self.assert_views()
        snapshot = self.store.author_snapshot('reddit', 'repeat')
        self.sources[0]['include_in_overview'] = 'True'
        self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertIn('REDDIT_SHARED', [row['title'] for row in self.store.rows(view='today')])

    def test_all_sources_browse_only_have_empty_overview_but_nonempty_sources_and_saved(self):
        settings = tuple(replace(policy, overview=False) for policy in self.store.settings)
        for view in ('today','unread'):
            query = queue_store.plan(settings, view=view, cutoff=NOW-86400)
            self.assertEqual(self.cache.execute(query.base+' SELECT count(*) FROM eligible',query.arguments).fetchone()[0], 0)
        counts = queue_store.count_values(self.cache, settings, NOW-86400)
        self.assertEqual(counts[1]['today'], (0,0))
        self.assertEqual(counts[1]['unread'], (0,0))
        self.assertEqual(counts[0]['reddit'], self.store.counts()[0]['reddit'])
        self.assertEqual(counts[1]['saved'], (1,1))

    def test_opt_out_wins_for_repeated_source_policies_and_source_ids_are_bound_values(self):
        settings = (*self.store.settings, replace(self.store.settings[0], overview=True))
        for view in ('today','unread'):
            query = queue_store.plan(settings, view=view, cutoff=NOW-86400)
            actual = self.cache.execute(query.base+' SELECT DISTINCT source_id FROM eligible',query.arguments).fetchall()
            self.assertNotIn(('reddit',), actual)
            self.assertEqual(queue_store.count_values(self.cache,settings,NOW-86400)[1][view], self.store.counts()[1][view])
        identity = "private' ? 日本語); DROP TABLE items; --"
        extra = replace(self.store.settings[0], identity=identity)
        query = queue_store.plan((extra,), view='unread')
        self.assertNotIn(identity, query.base)
        self.assertEqual(queue_store.count_values(self.cache,(extra,),NOW-86400)[1]['unread'], (0,0))

    def test_today_clock_does_not_invalidate_for_an_excluded_only_boundary(self):
        settings = tuple(replace(policy, overview=False) for policy in self.store.settings)
        self.store.settings = settings
        self.store.invalidate()
        self.store.counts()
        generation = self.store.clock_generation
        self.store.tick(NOW+2)
        self.assertEqual(self.store.clock_generation, generation)
        self.assertEqual(self.store.counts()[1]['today'], (0,0))

    def test_paging_and_key_selection_never_admit_excluded_representatives(self):
        for identity in ('reddit','news'):
            dashboard.cache_items(self.cache, identity, [post(f'{identity}_{index:03}',age=index,url=f'https://fixture.invalid/shared-{index}') for index in range(150)])
        self.store.sync()
        for view in ('today','unread'):
            rows = self.store.rows(view=view)
            self.assertEqual(len(rows), len(self.oracle(view)))
            for index in (0,63,64,127,149):
                row = rows[index]
                self.assertEqual(row['_source_id'], 'news')
                self.assertEqual(rows.find_index(row), index)
                self.assertEqual(item_body(row), row['title']+'_OWN_BODY_END')
        self.assertGreaterEqual(len(self.store.rows(source_id='reddit')), 150)
        self.assertIn('Saved meme', [row['title'] for row in self.store.rows(view='saved')])
        self.assert_views()

    def test_writer_catalog_and_collector_keep_browse_only_scope_without_new_cache_schema(self):
        catalog = cache_jobs.Catalog.freeze(self.sources,self.store.settings,dashboard.filter_values)
        self.assertIs(catalog.sources[0].policy.overview, False)
        mark = queue_handoff.Session.start(self.cache).observe(self.cache)
        scope = queue_handoff.Scope(tuple(source.policy for source in catalog.sources),False,NOW-86400)
        self.cache.execute('PRAGMA query_only=ON').close()
        snapshot = queue_handoff.Collector().capture(self.cache,mark,scope)
        self.assertEqual(snapshot.count_values(), self.store.counts())
        self.assertIs(snapshot.scope.settings[0].overview, False)

    def test_rendered_unread_header_and_health_scope_use_incumbent_layout_at_two_sizes(self):
        sources = self.physical()
        dashboard.add_combined_views(sources)
        selected = next(index for index, source in enumerate(sources) if source.get('view')=='unread')
        health = next(index for index, source in enumerate(sources) if source.get('view')=='health')
        for width in (96,180):
            with self.subTest(width=width), mock.patch.object(dashboard.curses, 'color_pair', return_value=0), \
                    mock.patch.object(dashboard.curses, 'ACS_HLINE', ord('-'), create=True), \
                    mock.patch.object(dashboard.curses, 'ACS_VLINE', ord('|'), create=True):
                grid = GridWindow(width=width,height=40)
                dashboard.draw(grid,sources,selected,sources[selected]['_items'],0,0,'Fixture','items','post',[])
                text = '\n'.join(grid.line(row) for row in range(40))
                self.assertIn('UNREAD', text)
                self.assertNotIn('ALL UNREAD', text)
                self.assertNotIn('UNREAD · UNREAD', text)
                grid.erase()
                rows = sources[health]['_items']
                index = next(index for index,row in enumerate(rows) if row['_health_source_id']=='reddit')
                dashboard.draw(grid,sources,health,rows,index,0,'Fixture','preview','post',[])
                text = '\n'.join(grid.line(row) for row in range(40))
                self.assertIn('Today / Unread: excluded;', text)


class OverviewTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix', 'requires an owned PTY')
    def test_owned_terminal_overview_source_saved_and_navigation(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-browse-input-') as directory:
            root = Path(directory)
            config, record, cache = root/'config.toml', root/'state.json', root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="reddit"\ntitle="Reddit"\ntype="rss"\n'
                              'url="https://fixture.invalid/reddit"\ninclude_in_overview=false\n'
                              '[[sources]]\nid="news"\ntitle="News"\ntype="rss"\nurl="https://fixture.invalid/news"\n')
            rows = {'reddit':[post('BROWSE_ONLY_'+str(index)) for index in range(20)], 'news':[post('OVERVIEW_NEWS')]}
            for items in rows.values():
                for item in items: item['published']=datetime.now(timezone.utc).isoformat()
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                for source in dashboard.load_sources(config):
                    key = dashboard.source_request_key(source)
                    dashboard.cache_items(connection, source['id'], rows[source['id']],
                                          http_state=dashboard.SourceRefresh(rows[source['id']],key,attempt_key=key))
                connection.execute("UPDATE items SET saved=1 WHERE source_id='reddit' AND position=0")
                connection.commit()
            bootstrap = f'''
import json
from pathlib import Path
import dashboard
draw=dashboard.draw
def tracked(*args,**kwargs):
    result=draw(*args,**kwargs)
    source=args[1][args[2]]
    item=args[3][args[4]] if args[3] else {{}}
    state={{'view':source.get('view',''),'source':source['id'],'title':item.get('title',''),
           'index':args[4],'items':len(args[3]),'focus':args[7]}}
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(target)
    return result
dashboard.draw=tracked
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.source_refresh=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('collection not due'))
dashboard.main()
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline = time.monotonic()+4
                    value = {}
                    while time.monotonic()<deadline:
                        if record.exists():
                            value = json.loads(record.read_text())
                            if predicate(value): return value
                        self.assertIsNone(terminal.wait(timeout=.05), 'reader exited early')
                    self.fail(f'queue state missing: {value}')
                terminal.read_until(b'SOURCES')
                await_state(lambda row: row['view']=='today' and row['title']=='OVERVIEW_NEWS' and row['items']==1)
                terminal.select_source('reddit')
                await_state(lambda row: row['source']=='reddit' and row['items']==20)
                terminal.write(b'\x1b[C\x1b[B')
                await_state(lambda row: row['source']=='reddit' and row['index']==1 and row['focus']=='items')
                terminal.write(b'\x1b[D')
                await_state(lambda row: row['focus']=='sources')
                terminal.select_source('__saved__')
                await_state(lambda row: row['view']=='saved' and row['title']=='BROWSE_ONLY_0')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM items WHERE source_id='reddit'").fetchone()[0],20)
                self.assertEqual(connection.execute("SELECT saved,hidden FROM items WHERE source_id='reddit' AND position=0").fetchone(),(1,0))


if __name__=='__main__':
    unittest.main()
