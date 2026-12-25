"""Owned-loopback HTTP/sips/PTY probe; no live sites, accounts or original cache."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_image_http import http_ui_probe

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--navigation', choices=('arrows', 'wheel'), default='arrows')
parser.add_argument('--quit-during-read', action='store_true')
parser.add_argument('--blocking-baseline', action='store_true', help='simulate old noncancellable reads with a 1.5-second fixture hold')
args = parser.parse_args()
if args.blocking_baseline and args.quit_during_read:
    parser.error('the blocking baseline is for navigation timing, not shutdown')
print(json.dumps(http_ui_probe(navigation=args.navigation, quit_during_read=args.quit_during_read,
                               blocking_baseline=args.blocking_baseline), indent=2))
