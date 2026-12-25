"""Readable plain-text tables without changing publisher data or reader state."""

import curses
import unittest
from unittest import mock

import dashboard
from test_dashboard import GridWindow
from test_investor_feeds import MICROSOFT


class HtmlTableTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_adjacent_cells_do_not_merge_metric_and_value(self):
        body = '<table><tr><th>Metric</th><th>Value</th></tr><tr><td>Sample revenue</td><td>42</td></tr></table>'
        self.assertEqual(dashboard.html_to_text(body), 'Metric | Value\nSample revenue | 42')

    def test_paragraphs_spans_and_line_breaks_stay_in_their_cell(self):
        body = ('<table><tr><td><p>Sample <strong>revenue</strong></p><p>not actual results</p></td>'
                '<td><span>$</span><span>1,234</span><br><span>million</span></td></tr></table>')
        self.assertEqual(dashboard.html_to_text(body), 'Sample revenue not actual results | $1,234 million')

    def test_blank_cells_and_literal_zero_keep_their_positions(self):
        body = ('<table><tr><th></th><th>FY26</th><th>FY25</th></tr>'
                '<tr><td>Change</td><td></td><td>0</td></tr>'
                '<tr><td></td><td></td><td></td></tr></table>')
        self.assertEqual(dashboard.html_to_text(body), '| FY26 | FY25\nChange | | 0\n| |')

    def test_merged_cells_are_labeled_without_repeating_the_value(self):
        body = ('<table><tr><th colspan="2">Three months</th><th rowspan="2">Metric</th></tr>'
                '<tr><td>FY26</td><td>FY25</td></tr></table>')
        self.assertEqual(dashboard.html_to_text(body), 'Three months [2 columns] | Metric [2 rows]\nFY26 | FY25')

    def test_invalid_span_attributes_do_not_crash_or_allocate_fake_cells(self):
        for span in ('0', '-2', 'not-a-number', '9' * 5000):
            with self.subTest(span=span[:20]):
                body = f'<table><tr><td colspan="{span}" rowspan="{span}">42</td><td>0</td></tr></table>'
                self.assertEqual(dashboard.html_to_text(body), '42 | 0')

    def test_caption_prose_and_separate_tables_keep_boundaries(self):
        body = ('BEFORE<table><caption>Fixture results</caption><tbody><tr><td>A</td><td>1</td></tr>'
                '</tbody></table>BETWEEN<table><tr><td>B</td><td>2</td></tr></table>AFTER')
        self.assertEqual(dashboard.html_to_text(body), 'BEFORE\nFixture results\nA | 1\nBETWEEN\nB | 2\nAFTER')

    def test_optional_cell_and_row_end_tags_do_not_drop_or_merge_values(self):
        body = '<table><tr><th>Metric<th>Value<tr><td>A<td>42<tr><td>B<td>0</table>TAIL'
        self.assertEqual(dashboard.html_to_text(body), 'Metric | Value\nA | 42\nB | 0\nTAIL')

    def test_unclosed_final_row_is_preserved_at_end_of_input(self):
        self.assertEqual(dashboard.html_to_text('<p>BEFORE</p><table><tr><td>LAST<td>42'), 'BEFORE\nLAST | 42')

    def test_nested_table_rows_remain_distinguishable_inside_outer_cell(self):
        body = ('<table><tr><td>Outer<table><tr><td>A</td><td>1</td></tr>'
                '<tr><td>B</td><td>2</td></tr></table>Tail</td><td>3</td></tr></table>')
        self.assertEqual(dashboard.html_to_text(body), 'Outer [A | 1] [B | 2] Tail | 3')

    def test_table_markup_in_hidden_content_does_not_change_visible_rows(self):
        body = ('<table><tr><td>A<style>.hidden { color: red }</style></td>'
                '<td><script>"<tr><td>SECRET</td></tr>"</script>42</td></tr></table>')
        self.assertEqual(dashboard.html_to_text(body), 'A | 42')

    def test_deep_nesting_bounds_row_buffering_and_preserves_text(self):
        body = '<table><tr><td>' * 2500 + 'DEEP_VALUE_42' + '</td></tr></table>' * 2500
        original = dashboard.TextExtractor.append_part
        depths = []

        def append(parser, value):
            depths.append(len(parser.rows))
            original(parser, value)

        with mock.patch.object(dashboard.TextExtractor, 'append_part', append):
            text = dashboard.html_to_text(body)
        self.assertEqual(text.count('DEEP_VALUE_42'), 1)
        self.assertLessEqual(max(depths), dashboard.TextExtractor.MAX_BUFFERED_ROWS)

    def test_links_images_entities_and_negative_values_are_preserved(self):
        body = ('<table><tr><td><a href="https://example.invalid/a?x=1&amp;y=2">R&amp;D</a></td>'
                '<td>(1,234)</td><td>-0.25%</td><td><img src="https://example.invalid/image.png"/></td></tr></table>')
        text, images, links = dashboard.html_details(body)
        self.assertEqual(text, 'R&D | (1,234) | -0.25% |')
        self.assertEqual(images, ('https://example.invalid/image.png',))
        self.assertEqual(links, ('https://example.invalid/a?x=1&y=2',))

    def test_large_tables_remain_complete_in_bounded_caches(self):
        body = '<table>' + ''.join(f'<tr><td>ROW_{index}</td><td>{index}</td></tr>' for index in range(2000)) + '</table>'
        text = dashboard.html_to_text(body)
        self.assertEqual(len(text.splitlines()), 2000)
        self.assertTrue(text.endswith('ROW_1999 | 1999'))
        for statistics in dashboard.content_cache_stats().values():
            self.assertLessEqual(statistics['estimated_bytes'], statistics['max_bytes'])

    def test_financial_feed_reader_has_separators_and_no_stale_table_at_both_widths(self):
        item = dashboard.load_feed('https://example.invalid/feed', lambda _: MICROSOFT)[0]
        replacement = {'title': 'Distinct next item', 'body': '<p>ONLY_NEXT_BODY</p>', 'url': 'https://example.invalid/next'}
        layout = dashboard.ReaderLayout()
        for width in (180, 96):
            reader_width = width - dashboard.pane_layout(width)[1] - 4
            text = '\n'.join(line for line, _ in layout.render(item, [], 'post', reader_width))
            self.assertIn('Fixture metric | Fixture value', text)
            self.assertIn('Sample revenue | 42', text)
            self.assertNotIn('Sample revenue42', text)
            self.assertIn('FULL_RESULTS_END', text)
            source = {'id': 'fixture', 'title': 'Synthetic feed', 'type': 'rss', '_items': [item, replacement]}
            window = GridWindow(width, 34)
            with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(window, [source], 0, [item, replacement], 1, 0, 'Synthetic fixture',
                               'preview', 'post', [], reader_action=1, reader_layout=layout)
            reader = '\n'.join(window.line(row)[dashboard.pane_layout(width)[1] + 2:] for row in range(3, 31))
            self.assertIn('ONLY_NEXT_BODY', reader)
            self.assertNotIn('Sample revenue', reader)
            self.assertIn('COPY LINK', '\n'.join(window.line(row) for row in range(34)))


if __name__ == '__main__':
    unittest.main()
