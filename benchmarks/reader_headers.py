"""Finite generated-reader header updates, including exact layout/cell parity.

No user archives, providers, media, native rendering or long-session leak proof.
First-body parsing is measured separately; it is not made asynchronous here.
"""
import argparse
import curses
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from test_dashboard import GridWindow


NOW = 1791936000


def fixture_body(kind, size):
    unit = 'Supplied article sentence with several words. ' if kind == 'plain' else '<p>Supplied article sentence.</p>'
    return '<p>OWN_FIRST</p>' + unit * (size // len(unit)) + '<p>OWN_COMPLETE_END</p>'


def probe(kind, size, repetitions):
    dashboard.clear_content_caches()
    item = {'source': 'Fixture', 'title': 'A complete generated article', 'published': '2026-10-14T00:00:00Z',
            'body': fixture_body(kind, size), 'image': 'https://fixture.invalid/image.png'}
    layout = dashboard.ReaderLayout()
    samples = []
    with mock.patch.object(dashboard.time, 'time', return_value=NOW) as clock:
        started = time.perf_counter()
        layout.render(item, [], 'post', 80)
        first_ms = (time.perf_counter() - started) * 1000
        before = dashboard.formatted_preview_lines.cache_info().misses
        for iteration in range(repetitions):
            clock.return_value = NOW + (iteration + 1) * 3600
            changed = {**item, 'title': f'Generated article, header {iteration}',
                       'sender': f'Fixture sender {iteration}', '_filter_reason': f'Fixture rule {iteration}'}
            options = {'preview_error': 'Preview unavailable. Open original; r refreshes.' if iteration % 2 else '',
                       'media_rows': 4 if iteration % 2 else 16}
            started = time.perf_counter()
            actual = layout.render(changed, [], 'post', 80, **options)
            samples.append((time.perf_counter() - started) * 1000)
            # Complete independent reconstruction is outside the timed update.
            expected = dashboard.formatted_preview_lines.__wrapped__(
                *dashboard.preview_arguments(changed, 80, **options))
            assert actual == expected and any('OWN_COMPLETE_END' in line for line, _ in actual)
        misses = dashboard.formatted_preview_lines.cache_info().misses - before
        caches = dashboard.content_cache_stats()
        assert all(row['estimated_bytes'] <= row['max_bytes'] and row['entries'] <= row['max_entries']
                   for row in caches.values())
    layout.clear()
    assert layout.key is None and not layout.lines
    dashboard.clear_content_caches()
    return {'kind': kind, 'body_chars': len(item['body']), 'first_complete_layout_ms': round(first_ms, 3),
            'header_update_median_ms': round(statistics.median(samples), 3),
            'header_update_max_ms': round(max(samples), 3), 'full_formatter_misses': misses,
            'header_samples_ms': [round(value, 3) for value in samples], 'complete_layout_parity': True,
            'cache_bounds_passed': True, 'active_layout_released': True}


def capture():
    frames = []
    item = {'source': 'Fixture', 'title': 'A long article keeps its own text as the header changes',
            'published': '2026-10-14T00:00:00Z', 'body': '<p>OWN_CONTEXT_VISIBLE</p>' * 40,
            'image': 'https://fixture.invalid/image.png', 'url': 'https://fixture.invalid/article'}
    source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [item]}
    with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True), \
         mock.patch.object(dashboard.time, 'time', return_value=NOW) as clock:
        for width in (96, 180):
            for state in ('age', 'preview-failure'):
                layout, window = dashboard.ReaderLayout(), GridWindow(width, 40)
                clock.return_value = NOW
                dashboard.draw(window, [source], 0, [item], 0, 0, 'Generated reader fixture', 'preview', 'post', [], reader_layout=layout)
                clock.return_value += 3600
                error = 'Preview unavailable. Open original; r refreshes.' if state == 'preview-failure' else ''
                dashboard.draw(window, [source], 0, [item], 0, 0, 'Generated reader fixture', 'preview', 'post', [], reader_layout=layout, preview_error=error)
                assert any('OWN_CONTEXT_VISIBLE' in window.line(row) for row in range(window.height))
                frames.append({'width': width, 'state': state, 'cells': window.cells})
                layout.clear()
    dashboard.clear_content_caches()
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', type=int, nargs='+', default=[100000, 500000])
    parser.add_argument('--repetitions', type=int, default=5)
    parser.add_argument('--terminal', action='store_true', help='also exercise raw wheel input in owned curses PTYs')
    parser.add_argument('--output', type=Path)
    options = parser.parse_args()
    if any(not 1000 <= size <= 1000000 for size in options.sizes) or not 1 <= options.repetitions <= 10:
        parser.error('sizes 1,000..1,000,000, repetitions 1..10')
    if options.output and not options.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')):
        report = {'python': sys.version.split()[0], 'dashboard_sha256': hashlib.sha256(Path(dashboard.__file__).read_bytes()).hexdigest(),
                  'scope': __doc__, 'fixtures': [probe(kind, size, options.repetitions)
                    for size in options.sizes for kind in ('plain', 'html')], 'frames': capture()}
        if options.terminal:
            from test_reader_headers import owned_header_probe
            report['owned_terminal'] = [owned_header_probe(width) for width in (96, 180)]
    if options.output:
        options.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({key: value for key, value in report.items() if key != 'frames'}, indent=2))


if __name__ == '__main__':
    main()
