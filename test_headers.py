"""Narrow pane headers retain identity and complete filter/search affordances."""
import curses
import unittest
from unittest import mock

import dashboard
from test_dashboard import GridWindow


class PaneHeaderTests(unittest.TestCase):
    def capture(self,source,width=96,*,filtered=False,query='',focus='items'):
        items=[] if source.get('view')=='health' else [{'title':'Fixture item','body':'OWN_HEADER_BODY_END'}]
        source={**source,'_items':items,'_display_items':items}
        window=GridWindow(width,24)
        with mock.patch.object(curses,'ACS_HLINE',0,create=True),mock.patch.object(curses,'ACS_VLINE',0,create=True):
            dashboard.draw(window,[source],0,items,0,0,'Fixture',focus,'post',[],
                           include_filtered=filtered,search_query=query)
        left,right=dashboard.pane_layout(width)
        return window,window.line(0)[left+2:right-1].strip()

    def test_minimum_width_today_retains_name_and_complete_filter_state(self):
        _,header=self.capture({'id':'today','title':'Today','type':'combined','view':'today'},filtered=True)
        self.assertEqual(header,'TODAY · 24H · ALL POSTS')

    def test_wide_today_retains_existing_full_scope_and_filter_copy(self):
        _,header=self.capture({'id':'today','title':'Today','type':'combined','view':'today'},180,filtered=True)
        self.assertEqual(header,'TODAY · 24H · ALL POSTS')

    def test_every_virtual_collection_keeps_a_readable_name_at_minimum_width(self):
        for view,title in dashboard.VIRTUAL_VIEWS:
            if view=='health':
                continue
            with self.subTest(view=view):
                _,header=self.capture({'id':view,'title':title,'type':'combined','view':view},filtered=True)
                self.assertTrue(header.startswith(title.upper()),header)
                self.assertIn('ALL POSTS',header)

    def test_long_names_are_ellipsized_not_reduced_to_one_letter(self):
        source={'id':'topic','title':'Business & finance updates','type':'combined','view':'topic:business & finance'}
        _,header=self.capture(source,filtered=True)
        self.assertTrue(header.startswith('BUSINESS'),header)
        self.assertIn('…',header)
        self.assertTrue(header.endswith('ALL POSTS'),header)

    def test_filter_count_and_search_indicator_remain_complete(self):
        source={'id':'feed','title':'Long source name with additional words','type':'rss','_filtered_count':'3'}
        _,header=self.capture(source,query='agent workflows and automation')
        self.assertIn('/',header)
        self.assertIn('3 FILTERED',header)
        self.assertIn('…',header)
        self.assertNotEqual(header[0:2],'L ',header)

    def test_source_health_preserves_newest_alignment(self):
        window,header=self.capture({'id':'health','title':'Source health','type':'combined','view':'health'})
        self.assertIn('FETCH / SOURCE',header)
        self.assertTrue(header.endswith('NEWEST'),header)
        left,right=dashboard.pane_layout(96)
        self.assertEqual(window.line(0)[right-8:right-2],'NEWEST')

    def test_headers_never_overwrite_reader_tabs_or_body_and_focus_is_preserved(self):
        source={'id':'feed','title':'Source with a very long name','type':'rss','_filtered_count':'99999999'}
        for width in (96,104,120,180):
            for focus in ('sources','items','preview'):
                with self.subTest(width=width,focus=focus):
                    window,header=self.capture(source,width,filtered=True,query='long search terms',focus=focus)
                    self.assertIn('ALL POSTS',header)
                    _,right=dashboard.pane_layout(width)
                    self.assertIn('[ITEM]',window.line(0)[right+2:])
                    left,_=dashboard.pane_layout(width)
                    self.assertEqual(bool(window.cells[0][left+2][1]&curses.A_REVERSE),focus=='items')
                    self.assertIn('OWN_HEADER_BODY_END', '\n'.join(window.line(row) for row in range(2,24)))


if __name__=='__main__':
    unittest.main()
