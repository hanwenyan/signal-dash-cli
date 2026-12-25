"""Run the same no-network refresh, reader, input and playback checks on demand."""
import argparse
import hashlib
import json
import platform
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
SUITES = (
    'test_brief', 'test_date_policy', 'test_publication_days',
    'test_refresh_batches', 'test_refresh_cadence',
    'test_dashboard.TerminalIntegrationTests.test_compact_layout_opens_the_selected_story_and_goes_back_to_its_list',
    'test_terminal_input', 'test_wheel_bursts', 'test_terminal_video',
    'test_native_video.NativeControlRoutingTests', 'test_video_playback.VideoHandoffTests',
)


def check(arguments, *, metrics=False):
    started = time.perf_counter()
    try:
        result = subprocess.run([sys.executable, '-W', 'error::ResourceWarning', *arguments],
                                cwd=ROOT, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return {'passed': False, 'error': 'Owned fixture exceeded 90 seconds.'}
    row = {'passed': result.returncode == 0, 'elapsed_seconds': round(time.perf_counter() - started, 3)}
    if result.returncode:
        row['error'] = (result.stderr + '\n' + result.stdout).strip()[-4000:]
    elif metrics:
        row['measurements'] = json.loads(result.stdout)
    elif match := re.search(r'Ran (\d+) tests?', result.stderr):
        row['tests'] = int(match[1])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args()
    files = (*ROOT.glob('*.py'), *ROOT.joinpath('benchmarks').glob('*.py'), ROOT / 'dashboard.toml')
    checksums = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in sorted(files)}
    measured = {
        'self_test': check(['dashboard.py', '--self-test']),
        'regressions': check(['-m', 'unittest', '-q', *SUITES]),
        'wheel': check(['benchmarks/wheel_scroll.py', '--samples', str(args.samples)], metrics=True),
        'reader': check(['benchmarks/reader_first_open.py', '--samples', str(args.samples)], metrics=True),
    }
    print(json.dumps({'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
                      'system': platform.system(), 'architecture': platform.machine(),
                      'samples': args.samples, 'runs': measured, 'source_sha256': checksums}, indent=2))
    return int(not all(row['passed'] for row in measured.values()))


if __name__ == '__main__':
    raise SystemExit(main())
