"""Finite source-media cost/parity probe, not native rendering or leak proof.

Generated complete RSS/HTML only. The control requests full text for metadata;
the installed path requests media. Both use the same bounded HTML cache and
current full-text parser. No public network, private config or media download.
Pressure is deliberately continuous and not equal-background-throughput work.
"""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import item_content
import dashboard
from benchmarks import refresh_contention


def fixture_items(kind, count=25):
    units = {'ordinary': '<p>Useful words and <b>emphasis</b>.</p>',
             'text-heavy': 'Complete useful paragraph. ',
             'markup-heavy': '<table><tr><td>A metric</td><td>42</td></tr></table>'}
    if kind not in units or type(count) is not int or not 1 <= count <= 100:
        raise ValueError('known fixture shape and count 1..100 required')
    rows = []
    for index in range(count):
        size = 524288 if index < 3 and kind != 'ordinary' else 4096
        unit = units[kind]
        body = f'<p>OWN_START_{index}</p>' + (unit * ((size + len(unit) - 1) // len(unit)))[:size]
        body += ('<a href="https://fixture.invalid/story?x=1&amp;y=2">Source</a>'
                 '<img src="https://fixture.invalid/image.png">' + f'<p>OWN_END_{index}</p>')
        rows.append({'title': f'{kind} {index}', 'url': f'https://reddit.com/r/fixture/comments/{index}/story',
                     'body': body})
    return rows


def probe(repetitions=3, *, pressure=False, capture=False):
    if type(repetitions) is not int or not 1 <= repetitions <= 5 or type(pressure) is not bool or type(capture) is not bool:
        raise ValueError('repetitions 1..5 and boolean pressure/capture required')
    reports, hashes, pressure_cases, frame_hashes = [], {}, [], []
    frames = []
    def forbidden(*args, **kwargs):
        raise AssertionError('network forbidden')
    try:
        with mock.patch.object(dashboard, 'fetch_url', forbidden):
            for strategy in ('full-text', 'media-only'):
                with contextlib.ExitStack() as stack:
                    if strategy == 'full-text':
                        stack.enter_context(mock.patch.object(item_content, 'html_images', lambda value: dashboard.html_details(value)[1]))
                        stack.enter_context(mock.patch.object(item_content, 'html_links', lambda value: dashboard.html_details(value)[2]))
                    for kind in ('ordinary', 'text-heavy', 'markup-heavy'):
                        payload = refresh_contention.rss_pressure_payload(fixture_items(kind))
                        samples = []
                        for _ in range(repetitions):
                            dashboard.clear_content_caches()
                            wall, cpu = time.perf_counter(), time.thread_time()
                            items = dashboard.load_feed('https://fixture.invalid/feed', lambda _: payload)
                            loaded = time.perf_counter()
                            ready = dashboard.prepare_source_items('fixture', items)
                            samples.append({'wall_ms': (time.perf_counter() - wall) * 1000,
                                            'thread_cpu_ms': (time.thread_time() - cpu) * 1000,
                                            'load_ms': (loaded - wall) * 1000})
                            complete = hashlib.sha256(repr(ready).encode()).hexdigest()
                            assert complete == hashes.setdefault(kind, complete), 'complete prepared rows changed'
                            assert all('OWN_END_' in item['body'] for item in items)
                        reports.append({'strategy': strategy, 'kind': kind, 'complete_sha256': complete,
                                        'samples': samples, 'cache': dashboard.html_details.cache_stats(),
                                        'summary': {key: statistics.median(row[key] for row in samples) for key in samples[0]}})
                    if capture:
                        from benchmarks.reader_first_open import capture as capture_reader
                        frames = capture_reader(items[0])
                        frame_hashes.append([hashlib.sha256(repr(frame).encode()).hexdigest() for frame in frames])
                    if pressure:
                        original = refresh_contention.pressure_items
                        large = fixture_items('markup-heavy', 3)
                        def structured(number=0, count=625, large=True, *, _original=original, _fixtures=large):
                            rows = _original(number, count, large)
                            if large:
                                for row, fixture in zip(rows, _fixtures):
                                    row['body'] = fixture['body']
                            return rows
                        dashboard.clear_content_caches()
                        with mock.patch.object(refresh_contention, 'pressure_items', structured):
                            result = refresh_contention.probe(5000, 8, repetitions, busy=1, cooperative=True,
                                                              parse_pressure=True, capture=capture)
                        pressure_cases.append(result)
            if pressure:
                assert pressure_cases[0]['archive_sha256'] == pressure_cases[1]['archive_sha256']
                assert pressure_cases[0]['frames'] == pressure_cases[1]['frames']
            if capture:
                assert frame_hashes[0] == frame_hashes[1], 'reader cells changed'
        return {'scope': __doc__, 'python': sys.version.split()[0], 'reports': reports,
                'pressure': pressure_cases, 'frames': frames, 'frame_hashes': frame_hashes,
                'source_hashes': {name: hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                                 for name in ('dashboard.py', 'content_cache.py', 'reader_work.py', 'rss_sources.py')},
                'probe_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    finally:
        dashboard.clear_content_caches()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repetitions', type=int, default=3)
    parser.add_argument('--pressure', action='store_true')
    parser.add_argument('--capture', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.repetitions <= 5:
        parser.error('repetitions 1..5 required')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    report = probe(args.repetitions, pressure=args.pressure, capture=args.capture)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'reports': [{key: row[key] for key in ('strategy', 'kind', 'summary', 'cache')} for row in report['reports']],
                      'pressure': [{key: row[key] for key in ('summary', 'background_preparations', 'elapsed_seconds')} for row in report['pressure']],
                      'frame_count': len(report['frames'])}, indent=2))


if __name__ == '__main__':
    main()
