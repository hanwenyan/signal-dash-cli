"""Generated packet checks and owned curses PTY Escape timings, not Ghostty.

No private config/cache, provider access, media or native app control. Optional
baseline is a saved dashboard.py; unchanged support modules come from this repo.
"""

import argparse
from collections import deque
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from test_dashboard import TerminalHarness


class Window:
    def __init__(self, packets):
        self.packets = deque((stamp, byte) for stamp, payload in packets for byte in payload)
        self.now = 0.0
        self.delay = 0

    def clock(self):
        return self.now

    def timeout(self, value):
        self.delay = value

    def getch(self):
        if self.packets and self.packets[0][0] <= self.now:
            return self.packets.popleft()[1]
        end = self.now + max(0, self.delay) / 1000
        if self.packets and self.packets[0][0] <= end:
            self.now = self.packets[0][0]
            return self.packets.popleft()[1]
        self.now = end
        return -1


def reader(module, window, timeout):
    if hasattr(module, 'InputReader'):
        value = module.InputReader(window, clock=window.clock)
        return lambda: value.read(timeout)

    def read():
        window.timeout(timeout)
        return module.read_key(window, timeout)
    return read


def packets(module):
    window = Window([(0, b'\x1b[<65;10;'), (.020, b'5Mq')])
    read = reader(module, window, 10)
    outputs = []
    for _ in range(50):
        value = read()
        if value != -1:
            outputs.append(value)
        if value == ord('q'):
            break
    else:
        raise AssertionError('bounded packet fixture did not reach quit')
    mouse = module.MouseEvent(9, 4, 3)
    split_ok = outputs == [mouse, ord('q')]
    escape = Window([(0, b'\x1b')])
    read = reader(module, escape, 10)
    for _ in range(50):
        if read() == 27:
            break
    else:
        raise AssertionError('bare Escape never completed')
    return {'split_wheel_and_next_key': 'passed' if split_ok else 'failed',
            'decoded_fixture_events': [list(value) if isinstance(value, module.MouseEvent) else value for value in outputs],
            'simulated_escape_wait_ms': round(escape.now * 1000, 3)}


def work(module, samples):
    window = Window([(0, b'\x1b[<65;10;5M' * samples)])
    read = reader(module, window, 0)
    timings = []
    expected = module.MouseEvent(9, 4, 3)
    for _ in range(samples):
        started = time.perf_counter()
        value = read()
        timings.append((time.perf_counter() - started) * 1_000_000)
        assert value == expected, 'complete packet changed'
    return {'samples': samples, 'median_us': round(statistics.median(timings), 3),
            'max_us': round(max(timings), 3), 'complete_packet_parity': True}


def pty_escape(baseline, samples):
    bootstrap = None
    if baseline:
        bootstrap = ('import importlib.util,sys; '
                     f'spec=importlib.util.spec_from_file_location("input_baseline",{str(baseline)!r}); '
                     'module=importlib.util.module_from_spec(spec); '
                     'sys.modules[spec.name]=module; spec.loader.exec_module(module); module.main()')
    values = []
    for _ in range(samples):
        with TerminalHarness('--diagnose-input', bootstrap=bootstrap) as terminal:
            terminal.read_until(b'Waiting for input')
            started = time.perf_counter()
            terminal.write(b'\x1b')
            result = terminal.wait()
            if result is None:
                result = terminal.process.wait(timeout=.5)
            assert result == 0, 'diagnostic did not exit cleanly on Escape'
            values.append((time.perf_counter() - started) * 1000)
    return {'samples': samples, 'median_ms': round(statistics.median(values), 3),
            'max_ms': round(max(values), 3)} if values else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, help='saved preceding dashboard.py')
    parser.add_argument('--packet-samples', type=int, default=1000)
    parser.add_argument('--pty-samples', type=int, default=3)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1 <= args.packet_samples <= 50000 or not 0 <= args.pty_samples <= 10:
        parser.error('packet-samples 1..50000; pty-samples 0..10')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    modules = [('current', dashboard, None)]
    if args.baseline:
        spec = importlib.util.spec_from_file_location('input_baseline', args.baseline)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        modules.insert(0, ('baseline', module, args.baseline))
    result = {'python': sys.version.split()[0], 'cases': {}}
    for label, module, baseline in modules:
        result['cases'][label] = {**packets(module), 'normal_packet_work': work(module, args.packet_samples),
                                  'owned_pty_escape': pty_escape(baseline, args.pty_samples)}
    assert result['cases']['current']['split_wheel_and_next_key'] == 'passed'
    result['scope'] = ('Generated simulated packet gaps, pure decoding work and owned curses PTY Escape-to-exit. '
                       'Not native Ghostty mouse/key-to-paint, public network, media FPS or long-session leak proof.')
    output = json.dumps(result, indent=2) + '\n'
    if args.output:
        args.output.write_text(output)
    print(output, end='')


if __name__ == '__main__':
    main()
