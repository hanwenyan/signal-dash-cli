"""Bounded author-filter context without bodies, policy changes or hidden writes."""
import contextlib
import curses
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import author_mutes
from author_panel import AuthorPanel
import dashboard
from item_store import BodyStore
from test_dashboard import TerminalHarness
from test_author_mutes import SOURCE


def posts():
    stamp = datetime.now(timezone.utc).isoformat()
    return [{'title':title, 'author':'/u/'+author, 'body':f'PRIVATE_TEST_BODY_{index}', 'published':stamp,
             'url':f'https://www.reddit.com/r/fixture/comments/example{index}/', '_kind':'feed'}
            for index,(title,author) in enumerate((('First MixedCase title','repeat'),
                                                 ('Other author title','other'),
                                                 ('Second title','repeat'),
                                                 ('Saved title','repeat'),
                                                 ('Hidden title','repeat'),
                                                 ('Third title','repeat'),
                                                 ('Fourth title','repeat')))]


class AuthorExamplesTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = dict(SOURCE)
        dashboard.cache_items(self.connection,self.source['id'],posts())
        rows = dashboard.cached_items(self.connection,self.source['id'])
        dashboard.set_item_flag(self.connection,self.source['id'],rows[3],'saved',True)
        dashboard.set_item_flag(self.connection,self.source['id'],rows[4],'hidden',True)
        self.panel = AuthorPanel(self.source,'repeat',('items','post',0,-1))

    def test_preview_preserves_original_titles_and_counts_without_reading_or_writing_bodies(self):
        before = self.connection.total_changes
        denied = []
        def authorize(action,table,column,*args):
            if action == sqlite3.SQLITE_READ and table == 'items' and column == 'data':
                denied.append(column)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(BodyStore,'read',side_effect=AssertionError('body read')):
                self.panel.refresh(self.connection,self.source)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.panel.examples,('First MixedCase title','Second title','Third title'))
        self.assertEqual(self.panel.choices[0].count,4)
        self.assertEqual(denied,[])
        self.assertEqual(self.connection.total_changes,before)

    def test_same_selection_uses_no_queries_and_changed_selection_loads_only_examples(self):
        author_mutes.set_muted(self.connection,self.source,'other',True)
        self.panel.refresh(self.connection,self.source)
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            for _ in range(100):
                self.panel.move(0)
                self.panel.refresh(self.connection,self.source)
                self.panel.render(45,30)
            self.assertEqual(statements,[])
            self.panel.move(1)
            self.panel.refresh(self.connection,self.source)
            self.assertEqual(self.panel.examples,('Other author title',))
            self.assertEqual(len(statements),1)
            self.assertNotIn('GROUP BY',statements[0].upper())
            self.assertIn('LIMIT 3',statements[0].upper())
        finally:
            self.connection.set_trace_callback(None)

    def test_flags_removal_and_refresh_cannot_leave_stale_examples(self):
        self.panel.refresh(self.connection,self.source)
        first = dashboard.cached_items(self.connection,self.source['id'])[0]
        dashboard.set_item_flag(self.connection,self.source['id'],first,'saved',True)
        self.panel.refresh(self.connection,self.source)
        self.assertEqual(self.panel.examples,('Second title','Third title','Fourth title'))
        author_mutes.set_muted(self.connection,self.source,'expired',True)
        self.panel.refresh(self.connection,self.source)
        self.panel.move(1)
        self.panel.refresh(self.connection,self.source)
        self.assertEqual(self.panel.examples,())
        self.assertIn('No matching cached posts.','\n'.join(line for line,_ in self.panel.render(45,30)))

    def test_selecting_an_author_with_no_eligible_posts_needs_no_extra_query(self):
        author_mutes.set_muted(self.connection,self.source,'expired',True)
        self.panel.refresh(self.connection,self.source)
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            self.panel.move(1)
            self.panel.refresh(self.connection,self.source)
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(self.panel.examples,())
        self.assertEqual(statements,[])

    def test_summary_fallback_bounds_and_control_characters_do_not_break_the_panel(self):
        self.connection.execute("UPDATE items SET summary='invalid-json' WHERE source_id=? AND position=0",(self.source['id'],))
        self.connection.commit()
        self.panel.refresh(self.connection,self.source)
        self.assertNotIn('first mixedcase title',self.panel.examples)  # Trigger invalidates stale projections.
        self.connection.execute('UPDATE items SET queue_version=? WHERE source_id=? AND position=0',
                                (dashboard.queue_store.PROJECTION_VERSION,self.source['id']))
        self.connection.commit()
        self.panel.refresh(self.connection,self.source)
        self.assertEqual(self.panel.examples[0],'first mixedcase title')
        rows = posts()
        rows[0]['title'] = '\x1b[31m' + 'X'*5000
        dashboard.cache_items(self.connection,self.source['id'],rows)
        self.panel.refresh(self.connection,self.source)
        self.assertLessEqual(len(self.panel.examples[0]),240)
        self.assertGreater(len(self.panel.examples[0]),200)
        self.assertTrue(all(ord(char)>=32 and not 127<=ord(char)<=159 for title in self.panel.examples for char in title))

    def test_configured_rules_and_scope_guards_keep_the_existing_policy(self):
        self.source['_configured_exclude_authors'] = '["repeat"]'
        self.panel.refresh(self.connection,self.source)
        self.assertEqual(self.panel.choices[0].action,'configured')
        self.assertEqual(self.panel.examples[0],'First MixedCase title')
        before = tuple(self.panel.examples)
        with self.assertRaises(ValueError):
            self.panel.refresh(self.connection,{**self.source,'url':'https://www.reddit.com/r/other/.rss'})
        self.assertEqual(self.panel.examples,before)
        self.assertEqual(author_mutes.read(self.connection,self.source),())

    def test_layout_keeps_selected_controls_visible_and_examples_are_not_click_targets(self):
        self.panel.refresh(self.connection,self.source)
        for width,height in ((44,20),(44,32),(100,24)):
            with self.subTest(width=width,height=height):
                lines = self.panel.render(width,height)
                text = '\n'.join(line for line,_ in lines)
                self.assertIn('Mute u/repeat',text)
                self.assertIn('First MixedCase title',text)
                self.assertNotIn('PRIVATE_TEST_BODY',text)
                self.assertNotIn('Saved title',text)
                self.assertNotIn('Hidden title',text)
                self.assertLessEqual(len(lines),height)
                self.assertTrue(all(len(line)<=width for line,_ in lines))
                for row,(line,_) in enumerate(lines,2):
                    if 'First MixedCase' in line:
                        self.assertNotIn(row,self.panel.targets)
        self.panel.error = 'Author controls unavailable. Esc returns.'
        self.assertNotIn('First MixedCase','\n'.join(line for line,_ in self.panel.render(44,20)))

    def test_long_titles_and_many_mutes_still_keep_the_selected_action_and_navigation(self):
        for index in range(12):
            author_mutes.set_muted(self.connection,self.source,f'past{index:02}',True)
        rows = posts()
        rows[0]['title'] = 'Long original title with more words ' * 20
        dashboard.cache_items(self.connection,self.source['id'],rows)
        self.panel.refresh(self.connection,self.source)
        for index in range(len(self.panel.choices)):
            self.panel.selected = index
            self.panel.refresh(self.connection,self.source)
            lines = self.panel.render(44,18)
            selected = [line for line,style in lines if style & curses.A_REVERSE]
            self.assertEqual(len(selected),1)
            self.assertIn(self.panel.choices[index].author,selected[0])
            self.assertLessEqual(len(lines),18)


class AuthorExampleInputTests(unittest.TestCase):
    def test_selection_previews_another_author_without_mutating_preferences_or_flags(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-author-preview-') as directory:
            root = Path(directory)
            config,cache = root/'source.toml',root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="reddit"\ntitle="Reddit fixture"\ntype="rss"\n'
                              'url="https://www.reddit.com/r/fixture/.rss"\ngroup=""\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,'reddit',posts())
                rows = dashboard.cached_items(connection,'reddit')
                dashboard.set_item_flag(connection,'reddit',rows[3],'saved',True)
                dashboard.set_item_flag(connection,'reddit',rows[4],'hidden',True)
                author_mutes.set_muted(connection,dict(SOURCE),'other',True)
                before = connection.execute('SELECT item_id,read,saved,hidden,data FROM items ORDER BY position').fetchall()
            bootstrap = (
                'import dashboard, json\n'
                'dashboard.refresh_source=lambda *args:dashboard.SourceRefresh(None)\n'
                'original_draw, frames = dashboard.draw, {}\n'
                'def draw(*args, **kwargs):\n'
                '    result = original_draw(*args, **kwargs)\n'
                '    panel = args[17]\n'
                '    if panel is not None and panel.choices:\n'
                '        window, choice = args[0], panel.choices[panel.selected]\n'
                '        height, width = window.getmaxyx()\n'
                '        left = dashboard.pane_layout(width)[1] + 2\n'
                '        frames[choice.author] = {"action":choice.action, "lines":[\n'
                '            window.instr(row,left,width-left-1).decode("utf-8")\n'
                '            for row in range(2,height-2)]}\n'
                '    return result\n'
                'dashboard.draw = draw\n'
                'dashboard.main()\n'
                'print("AUTHOR_PREVIEW_FRAMES=" + json.dumps(frames))\n'
            )
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'PRIVATE_TEST_BODY_0')
                terminal.select_source('reddit')
                terminal.write(b'a')
                terminal.read_until(b'Cached examples')
                terminal.write(b'\x1b[Bq')
                terminal.read_until(b'AUTHOR_PREVIEW_FRAMES=')
                self.assertEqual(terminal.wait(),0)
                frames = json.loads(terminal.output.split(b'AUTHOR_PREVIEW_FRAMES=',1)[1].splitlines()[0])
                # Curses can retain a shared " title" suffix and emit only
                # "Other author". Check the real window's preview cells,
                # not a contiguous substring of its incremental byte stream.
                first = '\n'.join(frames['repeat']['lines'])
                other = '\n'.join(frames['other']['lines'])
                self.assertIn('First MixedCase title',first)
                self.assertIn('Third title',first)
                self.assertNotIn('Saved title',first)
                self.assertNotIn('Hidden title',first)
                self.assertEqual(frames['other']['action'],'unmute')
                self.assertIn('Other author title',other)
                self.assertNotIn('First MixedCase title',other)
                self.assertNotIn('PRIVATE_TEST_BODY',other)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(author_mutes.read(connection,SOURCE),('other',))
                self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden,data FROM items ORDER BY position').fetchall(),before)
