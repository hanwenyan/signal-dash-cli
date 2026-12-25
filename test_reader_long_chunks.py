"""Long-word wrapping must preserve stdlib output without copying every suffix."""
import textwrap
import unittest
from unittest import mock

import reader_work


class CountedText(str):
    """Count slice sizes and whitespace-check inputs, not elapsed CI time."""
    def __new__(cls, value, counts):
        result = super().__new__(cls, value)
        result.counts = counts
        return result

    def __getitem__(self, key):
        result = super().__getitem__(key)
        if isinstance(key, slice):
            self.counts['sliced'] += len(result)
            return CountedText(result, self.counts)
        return result

    def strip(self, chars=None):
        self.counts['checked'] += len(self)
        return CountedText(super().strip(chars), self.counts)

    def rstrip(self, chars=None):
        self.counts['checked'] += len(self)
        return CountedText(super().rstrip(chars), self.counts)


class ReaderLongChunkTests(unittest.TestCase):
    def test_large_tokens_keep_every_standard_line(self):
        values = ('A' * 20000, '-' * 20000, '日本語🦀' * 5000,
                  'A' + '\u00a0' * 20000 + 'B', 'A' + '\u2003' * 20000,
                  'prefix ' + 'https://fixture.invalid/' + 'a' * 20000 + '?x=1&y=2')
        for value in values:
            for width in (1, 7, 61, 106):
                with self.subTest(prefix=value[:30], width=width):
                    self.assertEqual(reader_work._Wrapper(width, lambda: None).wrap(value),
                                     textwrap.wrap(value, width))

    def test_full_lines_and_leading_whitespace_keep_runtime_default_semantics(self):
        for width in (1, 2, 5, 31, 106):
            values = (' ' * 500 + 'B' * 500,
                      'A' + ' ' * (width - 1) + 'B' * 500,
                      'A' * width + 'B' * 500,
                      'A' * width + ' ' * 500 + 'B' * 500,
                      'A' + '\u00a0' * 500 + ' ' + 'B' * 500)
            for value in values:
                with self.subTest(width=width, prefix=value[:30]):
                    self.assertEqual(reader_work._Wrapper(width, lambda: None).wrap(value),
                                     textwrap.wrap(value, width))

    def test_hyphens_at_each_line_boundary_keep_default_breaks(self):
        for width in (1, 2, 7, 31, 106):
            values = ['A' * padding + '-' + 'B' * 250
                      for padding in range(max(0, width - 2), width + 3)]
            values += ['-' * 250 + 'A', 'A---' * 80, 'A-' + '-' * 250 + 'B']
            for value in values:
                with self.subTest(width=width, prefix=value[:30]):
                    self.assertEqual(reader_work._Wrapper(width, lambda: None).wrap(value),
                                     textwrap.wrap(value, width))

    def test_unbroken_token_slices_grow_linearly(self):
        for size in (16384, 65536):
            with self.subTest(size=size):
                counts = {'sliced': 0, 'checked': 0}
                value = 'A' * size
                lines = reader_work._Wrapper(61, lambda: None)._wrap_chunks(
                    [CountedText(value, counts)])
                self.assertEqual(lines, textwrap.wrap(value, 61))
                self.assertLessEqual(counts['sliced'], 4 * size + 2 * reader_work._SCAN_CHARS)

    def test_whitespace_checks_do_not_rescan_the_whole_unconsumed_token(self):
        for suffix in ('B', ''):
            with self.subTest(suffix=suffix):
                value = 'A' + '\u00a0' * 65536 + suffix
                counts = {'sliced': 0, 'checked': 0}
                lines = reader_work._Wrapper(61, lambda: None)._wrap_chunks(
                    [CountedText(value, counts)])
                self.assertEqual(lines, textwrap.wrap(value, 61))
                self.assertLessEqual(counts['checked'], 3 * len(value) + 2 * reader_work._SCAN_CHARS)
                self.assertLessEqual(counts['sliced'], 4 * len(value) + 2 * reader_work._SCAN_CHARS)

    def test_cancellation_interrupts_long_trailing_whitespace_checks(self):
        calls = []
        def check():
            calls.append(1)
            if len(calls) == 4:
                raise reader_work.ReaderCancelled('superseded')
        with self.assertRaises(reader_work.ReaderCancelled):
            reader_work._Wrapper(7, check)._wrap_chunks(
                ['A' + '\u00a0' * (8 * reader_work._SCAN_CHARS)])
        self.assertEqual(len(calls), 4)

    def test_paragraph_gaps_and_empty_paragraphs_are_unchanged(self):
        value = 'A' * 20000 + '\n\nnarrow é ' + 'B' * 500 + '\n'
        expected = []
        for paragraph in value.splitlines():
            expected.extend((line, 0) for line in (textwrap.wrap(paragraph, 61) or ['']))
            expected.append(('', 0))
        self.assertEqual(reader_work.wrap_body(value, 61, lambda: None), tuple(expected))

    def test_complete_benchmark_has_an_independent_standard_library_oracle(self):
        from benchmarks.reader_cpu import complete_probe
        with mock.patch.object(reader_work._Wrapper, '_wrap_chunks',
                               side_effect=AssertionError('oracle reused candidate wrapper')):
            result = complete_probe('token', 32768, 'stdlib')
        self.assertGreater(result['lines'], 0)


if __name__ == '__main__':
    unittest.main()
