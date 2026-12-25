#!/usr/bin/env python3
"""Finite owned-loopback transport overhead/cleanup; no public or private data."""
import argparse
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import resource
import statistics
import sys
import tempfile
import threading
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import http_client
import source_transport
from test_image_http import OwnedHTTPFixture
from test_source_transport import helper_for


def descriptors():
    count = 0
    for value in os.listdir('/dev/fd'):
        try:
            os.fstat(int(value))
        except OSError:
            continue  # Do not count the directory-listing descriptor itself.
        count += 1
    return count


def probe(samples):
    cold = {'descriptors':descriptors(), 'threads':threading.active_count()}
    # On this macOS runtime, the first empty HTTP fixture initializes one
    # persistent UNIX socket before any fetch. Separate that from request growth.
    with OwnedHTTPFixture():
        pass
    before = {'descriptors':descriptors(), 'threads':threading.active_count()}
    child_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    direct, managed = [], []
    peak = 0
    with OwnedHTTPFixture() as fixture, contextlib.closing(source_transport.SourceTransport()) as owner, \
         mock.patch.object(source_transport,'helper_command',return_value=helper_for(fixture,self_deadline=20)):
        url = fixture.origin+'/current'
        def validate(value):
            if value != url:
                raise AssertionError('only the owned endpoint is permitted')
        original = owner.processes._exit_status
        def peek(process):
            nonlocal peak
            peak = max(peak,len(owner.processes._active))
            return original(process)
        with mock.patch.object(owner.processes,'_exit_status',side_effect=peek):
            for _ in range(samples):
                started = time.monotonic()
                body = http_client.fetch_url(url,_validator=validate,_user_agent='Owned source benchmark')
                direct.append((time.monotonic()-started)*1000)
                assert body == fixture.payload
                started = time.monotonic()
                body = owner.fetch(url,user_agent='Owned source benchmark')
                managed.append((time.monotonic()-started)*1000)
                assert body == fixture.payload
                assert not owner.processes._active
        assert len(fixture.requests) == 2*samples
    child_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    after = {'descriptors':descriptors(), 'threads':threading.active_count()}
    assert before == after, (before,after)
    return {'samples_each':samples,'direct_median_ms':round(statistics.median(direct),3),
            'supervised_median_ms':round(statistics.median(managed),3),
            'supervised_min_ms':round(min(managed),3),'supervised_max_ms':round(max(managed),3),
            'sequential_peak_helpers':peak,'fixture_cold_before':cold,'before':before,'after':after,
            'child_cpu_seconds':round((child_after.ru_utime+child_after.ru_stime)-(child_before.ru_utime+child_before.ru_stime),4),
            'max_child_peak_rss_bytes':child_after.ru_maxrss*(1 if sys.platform=='darwin' else 1024),
            'binary_parity':'passed','all_helpers_reaped':True,
            'scope':'Finite generated warm local HTTP requests. Child startup/pipe/TLS-policy overhead, not native input/paint, public-network latency, app-wide RSS or a lifetime leak proof.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=20)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if not 1 <= args.samples <= 100:
        parser.error('--samples must be between 1 and 100')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    result = {'checked_at':datetime.now(timezone.utc).isoformat(),'python':sys.version.split()[0],**probe(args.samples)}
    output = json.dumps(result,indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output,end='')


if __name__=='__main__':
    main()
