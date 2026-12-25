"""Offline real image-priority/PTY probe; no accounts or live video platforms."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_image_priority import priority_probe

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--navigation',choices=('arrows','wheel'),default='arrows')
parser.add_argument('--return-to-first',action='store_true')
args=parser.parse_args()
print(json.dumps(priority_probe(navigation=args.navigation,return_to_first=args.return_to_first),indent=2))
