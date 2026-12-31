"""Stateless public source HTTP child. Binary body on stdout, status on stderr.

No dashboard, cache, configuration or account imports. Request values arrive
only over bounded stdin, never command arguments. Errors never echo them.
"""
import base64
import json
import math
import signal
import sys
import urllib.error

import http_client

MAX_REQUEST_BYTES = 16 * 1024
MAX_STATUS_BYTES = 4096
HTTP_SECONDS = 20
FIELDS = frozenset({"url", "headers", "data", "max_bytes", "allow_redirects", "user_agent", "want_metadata"})
OPTIONAL_FIELDS = frozenset({"truncate"})


def arm_deadline(seconds=HTTP_SECONDS):
    """Kernel-owned expiry also bounds a child after abrupt parent termination.

    No Python callback or extra timer/reader thread is needed to interrupt a
    blocked resolver/header/body operation. Library/test calls do not arm it.
    """
    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= HTTP_SECONDS:
        raise ValueError("invalid source HTTP child deadline")
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, seconds)


def request_options(payload):
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValueError("source HTTP request exceeds its byte limit")
    return validate_options(json.loads(payload))


def validate_options(value):
    if not isinstance(value, dict) or set(value) - OPTIONAL_FIELDS != FIELDS:
        raise ValueError("invalid source HTTP request fields")
    url, headers = value["url"], value["headers"]
    if (not isinstance(url, str) or not 1 <= len(url) <= 8192
            or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in url)):
        raise ValueError("invalid source HTTP URL")
    if not isinstance(headers, dict) or len(headers) > 32:
        raise ValueError("invalid source HTTP headers")
    for key, entry in headers.items():
        if (not isinstance(key, str) or not 1 <= len(key) <= 128
                or any(not (char.isascii() and (char.isalnum() or char == '-')) for char in key)
                or not isinstance(entry, str) or len(entry) > 4096
                or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in entry)):
            raise ValueError("invalid source HTTP header")
    agent = value["user_agent"]
    if (not isinstance(agent, str) or len(agent) > 4096
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in agent)):
        raise ValueError("invalid source HTTP agent")
    if type(value["max_bytes"]) is not int or not 1 <= value["max_bytes"] <= http_client.MAX_RESPONSE_BYTES:
        raise ValueError("invalid source HTTP response budget")
    if type(value["allow_redirects"]) is not bool or type(value["want_metadata"]) is not bool \
            or type(value.get("truncate", False)) is not bool:
        raise ValueError("invalid source HTTP policy")
    data = value["data"]
    if data is not None:
        if not isinstance(data, str) or len(data) > 4*((MAX_REQUEST_BYTES+2)//3):
            raise ValueError("invalid source HTTP request data")
        data = base64.b64decode(data, validate=True)
    return value, data


def emit(status, metadata, *, code=None, error_type=None):
    result = {"status": status, "metadata": metadata}
    if code is not None:
        result["code"] = code
    if error_type is not None:
        result["error_type"] = error_type
    encoded = json.dumps(result, ensure_ascii=True).encode("ascii")
    if len(encoded) > MAX_STATUS_BYTES:
        raise ValueError("source HTTP status exceeds its byte limit")
    sys.stderr.buffer.write(encoded)
    sys.stderr.buffer.flush()


def main():
    metadata = {}
    try:
        options, data = request_options(sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1))
        body = http_client.fetch_url(
            options["url"], headers=options["headers"], data=data,
            max_bytes=options["max_bytes"], allow_redirects=options["allow_redirects"],
            response_metadata=metadata if options["want_metadata"] else None,
            truncate=options.get("truncate", False), _user_agent=options["user_agent"],
        )
    except http_client.SourceNotModified:
        emit("not_modified", metadata)
        return 0
    except urllib.error.HTTPError as error:
        emit("http_error", {}, code=error.code)
        return 1
    except Exception as error:
        label = ('TimeoutError' if isinstance(error, urllib.error.URLError) and isinstance(error.reason, TimeoutError)
                 else type(error).__name__)
        emit("error", {}, error_type=label)
        return 1
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
    emit("ok", metadata)
    return 0


if __name__ == "__main__":
    arm_deadline()
    sys.exit(main())
