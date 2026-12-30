"""Stateless binary image fetch worker, using the shared public HTTP policy.

Request data travels on bounded stdin, not argv. This entry point never opens
configuration, cache, accounts or a UI and has no switch to bypass URL policy.
It does not import the dashboard or its UI/database/feed dependency graph.
"""
import json
import sys
from urllib.error import HTTPError

from image_previews import MAX_REQUEST_BYTES
from http_client import fetch_url


def main():
    request = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(request) > MAX_REQUEST_BYTES:
        raise ValueError('image HTTP request exceeds 16 KiB limit')
    packet = json.loads(request)
    if not isinstance(packet, dict) or set(packet) != {'url', 'user_agent'}:
        raise ValueError('image HTTP request must contain only URL and user agent')
    url, agent = packet['url'], packet['user_agent']
    if (not isinstance(url, str) or not isinstance(agent, str) or len(agent) > 1024
            or any(ord(char) < 32 for char in agent)):
        raise ValueError('invalid image HTTP request fields')
    payload = fetch_url(url, headers={'User-Agent': agent})
    sys.stdout.buffer.write(payload)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # The reason phrase of an HTTP error is the server's own text.
        print(f'HTTP {error.code}' if isinstance(error, HTTPError) else f'{type(error).__name__}: {error}', file=sys.stderr)
        raise SystemExit(1) from None
