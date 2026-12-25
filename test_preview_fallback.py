"""Failed media keeps reader context visible; no accounts, native graphics or HTTP."""
import base64
import contextlib
import curses
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow


class PreviewFallbackTests(unittest.TestCase):
    def setUp(self):
        self.cache = dashboard.open_cache(':memory:')
        self.addCleanup(self.cache.close)
        self.bodies = BodyStore(self.cache)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = {'id':'local','title':'Local media','type':'local',
                       'video':'/fixture/clip.mp4','body':'VIDEO_OWN_CONTEXT_END'}
        dashboard.commit_source_refresh(self.cache,self.source,
                                        dashboard.SourceRefresh(dashboard.source_items(self.source)))
        self.item = dashboard.cached_items(self.cache,'local',body_store=self.bodies)[0]

    def test_cached_video_has_a_poster_reference_and_failure_collapses_only_its_blank_slot(self):
        self.assertEqual(dashboard.item_images(self.item),['poster:/fixture/clip.mp4'])
        before = dashboard.preview_lines(self.item,40)
        after = dashboard.preview_lines(self.item,40,preview_error=dashboard.preview_failure_hint(self.item))
        index = lambda lines: next(i for i,(text,_) in enumerate(lines) if 'VIDEO_OWN_CONTEXT_END' in text)
        self.assertEqual(index(before),24)
        self.assertLess(index(after),12)
        self.assertIn('v plays video',' '.join(text for text,_ in after))
        self.assertEqual(self.item['video'],'/fixture/clip.mp4')

    def test_normal_image_slot_and_origin_are_unchanged(self):
        image = {'title':'Image','image':'https://fixture.invalid/image.png','body':'IMAGE_CONTEXT'}
        lines = dashboard.preview_lines(image,40)
        self.assertEqual(dashboard.preview_image_row(image,40),5)
        self.assertEqual([text for text,_ in lines][4:21],['']*17)
        self.assertEqual(next(i for i,(text,_) in enumerate(lines) if text=='IMAGE_CONTEXT'),24)

    def test_reader_rebuilds_on_failure_and_recovery_but_reuses_repeated_scroll_layout(self):
        reader = dashboard.ReaderLayout()
        before = reader.render(self.item,[],'post',40)
        failure = dashboard.preview_failure_hint(self.item)
        after = reader.render(self.item,[],'post',40,preview_error=failure)
        self.assertNotEqual(before,after)
        for _ in range(30):
            self.assertIs(reader.render(self.item,[],'post',40,preview_error=failure),after)
        self.assertEqual(reader.render(self.item,[],'post',40),before)
        self.assertEqual(self.bodies.cache_stats()['misses'],1)

    def test_failure_hint_does_not_change_comments_or_borrow_another_posts_body(self):
        reader = dashboard.ReaderLayout()
        comments = [{'author':'A','body':'COMMENT_OWN_END'}]
        before = reader.render(self.item,comments,'comments',40)
        self.assertEqual(reader.render(self.item,comments,'comments',40,preview_error='Preview unavailable.'),before)
        other = {'title':'Other','body':'OTHER_OWN_END','image':'https://fixture.invalid/image.png'}
        text = '\n'.join(row for row,_ in reader.render(other,[],'post',40,
                                                       preview_error=dashboard.preview_failure_hint(other)))
        self.assertIn('OTHER_OWN_END',text)
        self.assertNotIn('VIDEO_OWN_CONTEXT_END',text)

    def test_short_reader_shows_context_recovery_and_existing_footer_actions(self):
        self.item['url'] = 'https://fixture.invalid/original'
        source = {**self.source,'_items':[self.item],'_display_items':[self.item]}
        for width in (96,180):
            with self.subTest(width=width):
                grid = GridWindow(width,20)
                with mock.patch.object(curses,'ACS_HLINE',0,create=True),mock.patch.object(curses,'ACS_VLINE',0,create=True):
                    dashboard.draw(grid,[source],0,[self.item],0,0,'Failed preview','preview','post',[],
                                   preview_error=dashboard.preview_failure_hint(self.item))
                text = '\n'.join(grid.line(row) for row in range(20))
                self.assertIn('VIDEO_OWN_CONTEXT_END',text)
                self.assertIn('Preview unavailable.',text)
                self.assertIn('[ OPEN ORIGINAL ]',grid.line(17))
                self.assertIn('[ COPY LINK ]',grid.line(17))


class PreviewFailureControllerTests(unittest.TestCase):
    def exercise(self, renderer_failure):
        events, workers, show_calls = [], [], []
        source = {'id':'local','type':'local','title':'Local media','video':'/fixture/clip.mp4',
                  'body':'VIDEO_OWN_CONTEXT_END'}
        original_worker = dashboard.BackgroundWorker

        def worker(*args,**kwargs):
            result = original_worker(*args,**kwargs)
            workers.append(result)
            return result

        class Window(GridWindow):
            def __init__(self):
                # The renderer requires its full normal image slot to fit;
                # exercise a real show failure at the standard 40-row height.
                super().__init__(96,40 if renderer_failure else 20)
                self.deadline = time.monotonic()+5
            def clearok(self,*args): pass
            def keypad(self,*args): pass
            def timeout(self,*args): pass
            def getch(self):
                events.append('input')
                if 'Preview unavailable.' in '\n'.join(self.line(row) for row in range(self.height)):
                    self_text = '\n'.join(self.line(row) for row in range(self.height))
                    assert 'VIDEO_OWN_CONTEXT_END' in self_text
                    return ord('q')
                assert time.monotonic()<self.deadline,'failure did not repaint promptly'
                time.sleep(.002)
                return -1
            def refresh(self):
                if 'Preview unavailable.' in '\n'.join(self.line(row) for row in range(self.height)):
                    events.append('fallback_draw')

        class Image:
            key = None
            def clear(self): self.key=None
            def show(self,*args):
                events.append('failed_show')
                show_calls.append(1)
                return False

        def prepare(url,directory,*args):
            if not renderer_failure:
                raise OSError('controlled preview failure')
            path = Path(directory)/'prepared.png'
            path.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aN0sAAAAASUVORK5CYII='))
            return str(path)

        with tempfile.TemporaryDirectory(prefix='signal-dash-preview-fallback-') as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory)/'cache.sqlite3')) as cache, \
             contextlib.ExitStack() as patches:
            dashboard.commit_source_refresh(cache,source,dashboard.SourceRefresh(dashboard.source_items(source)))
            with contextlib.closing(BodyStore(cache)) as bodies:
                source['_items'] = source['_display_items'] = dashboard.cached_items(cache,'local',body_store=bodies)
                dashboard.load_source_state(cache,source)
                patches.enter_context(mock.patch.object(dashboard,'BackgroundWorker',side_effect=worker))
                patches.enter_context(mock.patch.object(dashboard,'InlineImage',Image))
                patches.enter_context(mock.patch.object(dashboard,'materialize_image',side_effect=prepare))
                patches.enter_context(mock.patch.object(dashboard,'clear_terminal_graphics'))
                patches.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network')))
                patches.enter_context(mock.patch.object(curses,'ACS_HLINE',0,create=True))
                patches.enter_context(mock.patch.object(curses,'ACS_VLINE',0,create=True))
                patches.enter_context(mock.patch.object(dashboard,'set_terminal_mouse'))
                dashboard._run_ui(Window(),[source],cache,'Controlled preview failure',bodies)
        for value in workers:
            self.assertTrue(value.closed)
            for thread in value.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())
        self.assertIn('fallback_draw',events)
        if renderer_failure:
            self.assertEqual(len(show_calls),1)
            start,end = events.index('failed_show'),events.index('fallback_draw')
            self.assertNotIn('input',events[start+1:end],'renderer failure waited for another key to repaint')
        else:
            self.assertEqual(show_calls,[])

    def test_worker_failure_keeps_context_visible_without_native_render_attempts(self):
        self.exercise(False)

    def test_renderer_failure_repaints_immediately_and_does_not_spin_retrying(self):
        self.exercise(True)


if __name__=='__main__':
    unittest.main()
