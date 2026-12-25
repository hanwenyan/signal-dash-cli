"""Disposable local-video demo. No feeds, accounts, network, or original cache."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', type=Path, help='an existing local clip; otherwise generate a silent test pattern')
    args = parser.parse_args()
    if not shutil.which('mpv'):
        parser.error('mpv is required (brew install mpv)')
    if args.video and not args.video.expanduser().is_file():
        parser.error('the supplied local video does not exist')
    if not args.video and not shutil.which('ffmpeg'):
        parser.error('generating the test clip needs ffmpeg; alternatively pass --video /path/to/clip')
    app = Path(__file__).resolve().parents[1] / 'dashboard.py'
    with tempfile.TemporaryDirectory(prefix='signal-dash-local-video-demo-') as directory:
        root = Path(directory)
        clip = args.video.expanduser().resolve() if args.video else root / 'local-test.mkv'
        if not args.video:
            subprocess.run([
                'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                '-i', 'testsrc2=size=640x360:rate=30', '-t', '10', '-c:v', 'ffv1', '-an', str(clip),
            ], check=True, timeout=20)
        fixture = root / 'local-video.json'
        fixture.write_text(json.dumps([{
            'source': 'Local video test', 'title': clip.name, 'video': str(clip),
            'body': 'Tab focuses the clip; Enter or v starts it. Space pauses/resumes. '
                    'q stops playback and returns; q again closes this disposable demo. '
                    '1 selects Kitty (reader pane); 2 selects TCT (full terminal); '
                    '3 selects a separate GPU window to bypass terminal frame transfer. '
                    'The generated test clip is silent. No personal feeds or cache are opened.',
        }]))
        # Run the UI in this process so Ctrl-C cannot leave a child dashboard
        # behind while its temporary fixtures are being removed.
        sys.path.insert(0, str(app.parent))
        import dashboard
        sys.argv = [str(app), '--json', str(fixture), '--cache', ':memory:']
        dashboard.main()
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
