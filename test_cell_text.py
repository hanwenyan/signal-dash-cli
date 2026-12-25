"""Titles and bodies are measured in terminal cells, not characters."""
import random
import textwrap
import time
import unittest

import cell_text


class CellTextTests(unittest.TestCase):
    def test_ascii_layout_is_exactly_textwrap(self):
        rng = random.Random(7)
        for _ in range(300):
            text = ' '.join('x-' * rng.randrange(1, 9) + 'y' * rng.randrange(0, 40) for _ in range(rng.randrange(0, 12)))
            width = rng.randrange(1, 60)
            self.assertEqual(cell_text.wrap(text, width), textwrap.wrap(text, width))

    def test_wrapped_lines_fit_and_keep_every_visible_character(self):
        rng = random.Random(8)
        alphabet = '型模发布，。「」日本語abc é한글🚀 -"’  '
        for _ in range(600):
            text = ''.join(rng.choice(alphabet) for _ in range(rng.randrange(0, 160)))
            width = rng.randrange(8, 50)
            lines = cell_text.wrap(text, width)
            self.assertTrue(all(0 < cell_text.cells(line) <= width for line in lines), (text, width, lines))
            self.assertEqual(''.join(''.join(lines).split()), ''.join(text.split()))

    def test_closing_punctuation_does_not_start_a_line(self):
        lines = cell_text.wrap('性能相比上一代，' * 12, 15)
        self.assertFalse([line for line in lines if line.startswith('，')])

    def test_long_word_fills_the_line_and_stays_linear(self):
        self.assertEqual(cell_text.wrap('型 ' + 'B' * 20, 10), ['型 ' + 'B' * 7, 'B' * 10, 'BBB'])
        started = time.perf_counter()
        lines = cell_text.wrap('型 ' + 'B' * 1_000_000, 61)
        self.assertLess(time.perf_counter() - started, 5)
        self.assertEqual(sum(line.count('B') for line in lines), 1_000_000)

    def test_a_pane_narrower_than_one_character_still_terminates(self):
        self.assertEqual(cell_text.wrap('型模', 1), ['型', '模'])

    def test_clip_and_pad_use_cells_and_remove_control_characters(self):
        self.assertEqual(cell_text.clip('通义千问', 5), '通义')
        self.assertEqual(cell_text.pad('通义千问', 5), '通义 ')
        self.assertEqual(cell_text.pad('abc', 5), 'abc  ')
        self.assertEqual(cell_text.clip('a\x00b\nc\x1b[2J', 9), 'a b c [2J')
        self.assertEqual(cell_text.clip('abc', -1), '')

    def test_cancellation_reaches_wide_text(self):
        class Stop(Exception):
            pass
        def check():
            raise Stop
        with self.assertRaises(Stop):
            cell_text.wrap('型' * 100, 20, check=check)


if __name__ == '__main__':
    unittest.main()
