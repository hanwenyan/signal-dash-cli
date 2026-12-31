"""Cancellable background source HTTP; reuse the owned bounded process reader.

The context is worker-local. Synchronous library callers retain the shared
HTTP facade. No extra reader thread, response cache or UI output is introduced.
"""
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
from pathlib import Path
import signal
import subprocess
import sys
import urllib.error

import http_client
from image_previews import PreviewCancelled, PreviewProcesses
from source_http_worker import HTTP_SECONDS, MAX_REQUEST_BYTES, MAX_STATUS_BYTES, validate_options

_current = ContextVar("dashboard_source_transport", default=None)


def current():
    return _current.get()


def helper_command():
    return [sys.executable, str(Path(__file__).with_name("source_http_worker.py"))]


class SourceCancelled(RuntimeError):
    pass


class SourceTransport:
    def __init__(self, *, timeout=HTTP_SECONDS):
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= HTTP_SECONDS:
            raise ValueError("source HTTP deadline must be finite and between zero and 20 seconds")
        self.timeout = timeout
        self.processes = PreviewProcesses()

    @contextmanager
    def activate(self):
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    def close(self):
        self.processes.close()

    def check(self):
        """Also stop owned CPU parsing after this worker is closed."""
        try:
            self.processes.check()
        except PreviewCancelled:
            raise SourceCancelled("source preparation cancelled") from None

    def fetch(self, url, *, headers=None, data=None, max_bytes=http_client.MAX_RESPONSE_BYTES,
              response_metadata=None, allow_redirects=True, user_agent=None, timeout=None, truncate=False):
        seconds = self.timeout if timeout is None else timeout
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or not 0 < seconds <= self.timeout):
            raise ValueError('source request deadline must fit the owning transport deadline')
        if data is not None and not isinstance(data, bytes):
            raise ValueError("source HTTP request data must be bytes")
        if data is not None and len(data) > MAX_REQUEST_BYTES:
            raise ValueError("source HTTP request data exceeds its byte limit")
        if headers is not None and (not isinstance(headers, dict) or len(headers) > 32):
            raise ValueError("invalid source HTTP request headers")
        request = {"url": url, "headers": dict(headers or {}),
                   "data": base64.b64encode(data).decode("ascii") if data is not None else None,
                   "max_bytes": max_bytes, "allow_redirects": allow_redirects,
                   "user_agent": http_client.http_user_agent() if user_agent is None else user_agent,
                   "want_metadata": response_metadata is not None}
        if truncate:
            request["truncate"] = True
        validate_options(request)  # Bound individual fields before JSON allocation.
        encoded = json.dumps(request, ensure_ascii=True).encode("ascii")
        if len(encoded) > MAX_REQUEST_BYTES:
            raise ValueError("source HTTP request exceeds 16 KiB; keeping cached content")
        try:
            result = self.processes.run(
                helper_command(), text=False, input=encoded, timeout=seconds,
                max_stdout_bytes=max_bytes,
            )
        except PreviewCancelled:
            raise SourceCancelled("source HTTP request cancelled") from None
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"source HTTP request exceeded {seconds:g}s; keeping cached content") from None
        except ValueError:
            raise ValueError("source HTTP helper exceeded its transport limits; keeping cached content") from None
        if result.returncode == -signal.SIGALRM:
            raise TimeoutError("source HTTP child deadline reached; keeping cached content")
        status = self._status(result)
        if status["status"] == "http_error":
            error = urllib.error.HTTPError(url, status["code"], "public source request failed", {}, None)
            error.close()  # Match shared transport's already-closed error response.
            raise error
        if status["status"] == "error":
            if status['error_type'] == 'TimeoutError':
                raise TimeoutError('source HTTP request timed out; keeping cached content')
            raise RuntimeError(f"public source request failed: {status['error_type']}; keeping cached content")
        if status["status"] == "not_modified" and response_metadata is None:
            raise ValueError("unexpected source HTTP 304; keeping cached content")
        if response_metadata is not None:
            if set(status["metadata"])-{'response_url'} != {"reusable", "etag", "last_modified", "invalid_validator"}:
                raise ValueError("missing source HTTP metadata; keeping cached content")
            response_metadata.update(status["metadata"])
        if status["status"] == "not_modified":
            raise http_client.SourceNotModified
        return result.stdout

    @staticmethod
    def _status(result):
        message = "invalid source HTTP response; keeping cached content"
        if not isinstance(result.stderr, bytes) or len(result.stderr) > MAX_STATUS_BYTES:
            raise ValueError(message)
        try:
            value = json.loads(result.stderr)
        except (ValueError, RecursionError):
            raise ValueError(message) from None
        if not isinstance(value, dict):
            raise ValueError(message)
        status = value.get("status")
        fields = {"status", "metadata"}
        if status == "http_error":
            fields.add("code")
            if type(value.get("code")) is not int or not 100 <= value["code"] <= 599:
                raise ValueError(message)
        elif status == "error":
            fields.add("error_type")
            label = value.get("error_type")
            if not isinstance(label, str) or not 1 <= len(label) <= 64 or not label.isascii() or not label.isidentifier():
                raise ValueError(message)
        elif status not in {"ok", "not_modified"}:
            raise ValueError(message)
        if set(value) != fields or not isinstance(result.stdout, bytes):
            raise ValueError(message)
        if type(result.returncode) is not int or result.returncode != (0 if status in {"ok", "not_modified"} else 1):
            raise ValueError(message)
        if status != "ok" and result.stdout:
            raise ValueError(message)
        metadata = value["metadata"]
        if not isinstance(metadata, dict) or set(metadata) - {"reusable", "etag", "last_modified", "invalid_validator", "response_url"}:
            raise ValueError(message)
        if metadata and (set(metadata)-{'response_url'} != {"reusable", "etag", "last_modified", "invalid_validator"}
                         or status not in {"ok", "not_modified"}):
            raise ValueError(message)
        if 'response_url' in metadata and any(metadata.get(key) for key in ('reusable','etag','last_modified')):
            raise ValueError(message)
        for key, entry in metadata.items():
            if key=='response_url':
                if status!='ok' or not isinstance(entry,str) or (entry and http_client.safe_response_url(entry)!=entry):
                    raise ValueError(message)
                continue
            if not isinstance(entry, str) or len(entry) > 1024:
                raise ValueError(message)
            if key in {"reusable", "invalid_validator"}:
                valid = entry in {"", "1"}
            else:
                valid = not entry or http_client.safe_http_validator(entry, key) == entry
            if not valid:
                raise ValueError(message)
        return value
