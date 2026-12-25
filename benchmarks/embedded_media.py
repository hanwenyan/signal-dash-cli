"""Disposable image/gallery/video demo; generated local files, no personal sources."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def make_items(root: Path) -> list[dict[str, str]]:
    images = []
    for name, size in (('landscape', '960x540'), ('portrait', '600x1000'), ('square', '800x800')):
        destination = root / f'{name}.png'
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                        '-i', f'testsrc2=size={size}:rate=1', '-frames:v', '1', '-update', '1',
                        str(destination)], check=True, timeout=10)
        images.append(str(destination))
    clip = root / 'silent-video.mkv'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                    '-i', 'testsrc2=size=640x360:rate=30', '-t', '6', '-c:v', 'ffv1', '-an',
                    str(clip)], check=True, timeout=20)
    return [
        {'title': 'Gallery: landscape, portrait, square', 'images': json.dumps(images),
         'body': 'Click Prev / Next, or focus the reader and use [ / ]. '
                 'e or Expand uses more reader space; e or Fit restores the compact preview. '
                 'Circles should stay round, including after resizing. '
                 'Arrow keys still move between panes; Up/Down scrolls this text. '
                 'This is a disposable local demo: no feeds, network, accounts or personal cache.'},
        {'title': 'Portrait: check image height and space for context', 'image': images[1],
         'body': 'This tall image should not stretch to fill the pane. Expand increases the '
                 'preview budget, without downloading or converting another image. '
                 'Selecting a different post returns to the compact size.'},
        {'title': 'Video: poster preview and the existing player', 'video': str(clip),
         'body': 'Click Play or press Enter / v. Space pauses, arrows seek, and q returns. '
                 'This generated clip is silent. Playback uses your existing Kitty / TCT / '
                 'GPU-window selection; this demo does not change the video backend.'},
        {'title': 'Missing image: navigation and context still work', 'image': str(root / 'missing.png'),
         'body': 'The failed preview should collapse, leaving this context visible. '
                 'Expand is disabled; you can still select another post, scroll, or quit.'},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not shutil.which('ffmpeg'):
        parser.error('generating the demo needs ffmpeg (brew install ffmpeg)')
    app = Path(__file__).resolve().parents[1] / 'dashboard.py'
    with tempfile.TemporaryDirectory(prefix='signal-dash-embedded-media-demo-') as directory:
        root = Path(directory)
        fixture = root / 'Media-demo.json'
        fixture.write_text(json.dumps(make_items(root)))
        sys.path.insert(0, str(app.parent))
        import dashboard
        # Stay in this process, so Ctrl-C cannot orphan a dashboard child using
        # fixtures after their temporary directory has been removed.
        sys.argv = [str(app), '--json', str(fixture), '--cache', ':memory:']
        dashboard.main()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
