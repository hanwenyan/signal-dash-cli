"""Offline sips/file-cache probe. Only reads explicitly supplied image fixtures.

Usage: python3 benchmarks/image_previews.py --image /absolute/test-photo.jpg
This measures preparation and file budgets, not native terminal/GPU performance.
"""
import argparse
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import image_previews

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--image', type=Path, action='append', required=True)
parser.add_argument('--repetitions', type=int, default=3)
args = parser.parse_args()
if not 1 <= args.repetitions <= 20:
    parser.error('--repetitions must be between 1 and 20')
rows = []
with tempfile.TemporaryDirectory(prefix='signal-dash-image-probe-') as directory:
    root = Path(directory)
    cache = image_previews.PreviewCache(root)
    for source in args.image:
        source = source.resolve()
        samples = []
        for _ in range(args.repetitions):
            started = time.perf_counter()
            target = Path(dashboard.materialize_image(str(source), root))
            samples.append((time.perf_counter() - started) * 1000)
        width, height = dashboard.png_dimensions(target)
        assert max(width, height) <= image_previews.MAX_PREVIEW_EDGE
        assert target.stat().st_size <= image_previews.MAX_PREVIEW_BYTES
        cache.put(str(source), str(target))
        assert cache.byte_count <= image_previews.MAX_CACHE_BYTES and len(cache) <= dashboard.MAX_IMAGES_CACHED
        rows.append({'fixture': source.name, 'source_bytes': source.stat().st_size,
                     'preview_bytes': target.stat().st_size, 'dimensions': [width, height],
                     'rgba_decoded_bytes': width * height * 4,
                     'preparation_median_ms': round(statistics.median(samples), 2),
                     'preparation_samples_ms': [round(value, 2) for value in samples]})
    cache_stats = {'entries': len(cache), 'bytes': cache.byte_count,
                   'max_entries': cache.max_entries, 'max_bytes': cache.max_bytes}
print(json.dumps({'python': sys.version.split()[0], 'fixtures': rows, 'cache': cache_stats,
                  'scope': 'Offline explicit fixtures, actual sips; not native terminal/GPU/network.'}, indent=2))
