#!/usr/bin/env python3
"""Finite cold-Python HTTP-child overhead on one owned plaintext loopback origin.

No public network, original config/cache, accounts, article pages or media
downloads. The fixture supplies generated PNG bytes. OS/disk caches may be warm;
this does not measure TLS handshake, native terminal latency, frames or FPS.
"""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from test_image_http import OwnedHTTPFixture


def measure(count):
    direct, managed = [], []
    with OwnedHTTPFixture() as fixture:
        original = dashboard.validate_public_http_url

        def validate(url):
            parsed = dashboard.urllib.parse.urlsplit(url)
            if parsed.scheme + "://" + parsed.netloc == fixture.origin:
                return
            return original(url)

        owner = dashboard.PreviewProcesses()
        try:
            with mock.patch.object(dashboard, "validate_public_http_url", side_effect=validate), \
                    mock.patch.object(dashboard, "image_http_command", side_effect=fixture.helper_command):
                for _ in range(count):
                    started = time.perf_counter()
                    first = dashboard.fetch_url(fixture.origin + "/current")
                    direct.append((time.perf_counter() - started) * 1000)
                    started = time.perf_counter()
                    second = dashboard.fetch_image_bytes(fixture.origin + "/current", owner)
                    managed.append((time.perf_counter() - started) * 1000)
                    assert first == second == fixture.payload
                    assert not (owner._active or owner._jobs)
            assert len(fixture.requests) == count * 2
        finally:
            owner.close()
    started = time.perf_counter()
    probe = subprocess.run(
        [sys.executable, "-c", "import image_http,json,sys; print(json.dumps(sorted(set(sys.modules) & "
         "{'dashboard','feed_sources','finance_sources','queue_store','queue_search','cache_backend','item_store','curses','sqlite3'})))"],
        cwd=Path(dashboard.__file__).parent, capture_output=True, text=True, timeout=5,
    )
    assert probe.returncode == 0, probe.stderr
    imports = json.loads(probe.stdout)
    return {
        "python": sys.version.split()[0], "samples": count,
        "direct_ms": [round(value, 3) for value in direct],
        "managed_ms": [round(value, 3) for value in managed],
        "direct_median_ms": round(statistics.median(direct), 3),
        "managed_median_ms": round(statistics.median(managed), 3),
        "paired_overhead_median_ms": round(statistics.median(right - left for left, right in zip(direct, managed)), 3),
        "separate_import_process_ms": round((time.perf_counter() - started) * 1000, 3),
        "loaded_application_modules": imports, "workers_closed": owner._closed.is_set(),
        "response_identity": "all generated binary bodies matched", "requests": count * 2,
        "source_sha256": {name: hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                          for name in ("dashboard.py", "image_http.py", "image_previews.py", "test_image_http.py")},
        "scope": "Finite paired owned plaintext-loopback reads. Every managed read starts a fresh Python child; "
                 "OS/disk caches can be warm. Not public-network/TLS latency, native Ghostty paint/FPS, "
                 "process RSS or long-session leak proof.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.samples <= 20:
        parser.error("--samples must be between 1 and 20")
    print(json.dumps(measure(args.samples), indent=2))


if __name__ == "__main__":
    main()
