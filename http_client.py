"""Shared, bounded public HTTP transport without UI, config, cache or accounts.

Used by the dashboard and the stateless image child. The private dependency
hooks keep the dashboard facade's existing test seams; they are not request
fields, CLI switches or a production private-address bypass.
"""

from collections.abc import Callable
from email.utils import parsedate_to_datetime
import gzip
import io
import ipaddress
import os
from pathlib import Path
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request


MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class SourceNotModified(Exception):
    """A conditional HTTP response with no body to parse."""


def http_user_agent() -> str:
    return os.getenv("REDDIT_USER_AGENT", "GhosttyDashboard/0.1 (personal reader)")


def safe_http_validator(value: str, kind: str) -> str:
    if len(value) > 1024 or not all(32 <= ord(character) <= 126 for character in value):
        return ""
    if kind == "etag":
        tag = value.removeprefix("W/")
        return value if len(tag) >= 2 and tag.startswith('"') and tag.endswith('"') and '"' not in tag[1:-1] else ""
    try:
        date = parsedate_to_datetime(value)
        return value if date.tzinfo is not None else ""
    except (ValueError, TypeError):
        return ""


def http_response_metadata(headers: object, redirected: bool = False) -> dict[str, str]:
    directives = {part.strip().split("=", 1)[0].lower() for part in headers.get("Cache-Control", "").split(",")}
    varies = {part.strip().lower() for part in headers.get("Vary", "").split(",") if part.strip()}
    reusable = not redirected and "no-store" not in directives and varies <= {"accept-encoding", "user-agent"}
    raw_tag, raw_modified = headers.get("ETag", ""), headers.get("Last-Modified", "")
    tag, modified = safe_http_validator(raw_tag, "etag"), safe_http_validator(raw_modified, "last_modified")
    return {"reusable": "1" if reusable else "",
            "etag": tag if reusable else "", "last_modified": modified if reusable else "",
            "invalid_validator": "1" if (raw_tag and not tag) or (raw_modified and not modified) else ""}


def safe_response_url(value):
    """An optional, bounded URI for parsing; no DNS lookup or new request."""
    if (not isinstance(value,str) or len(value)>2048 or not value.isascii()
            or any(ord(char)<=32 or ord(char)>=127 or char in '\\"' for char in value)):
        return ''
    try:
        parsed=urllib.parse.urlsplit(value)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username is not None or parsed.password is not None:return ''
        parsed.port
    except ValueError:return ''
    return value


def validate_public_http_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL must use HTTP(S)")
    try:
        addresses = [ipaddress.ip_address(parsed.hostname)]
    except ValueError:
        addresses = {
            ipaddress.ip_address(result[4][0])
            for result in socket.getaddrinfo(
                parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
            )
        }
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("URL resolves to a non-public address")


class PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_redirects: bool = True) -> None:
        super().__init__()
        self.allow_redirects = allow_redirects

    def validate_redirect(self, url: str) -> None:
        validate_public_http_url(url)

    def redirect_request(self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str) -> object:
        if not self.allow_redirects:
            fp.close()
            raise ValueError("this source does not allow redirects; keeping cached content")
        try:
            self.validate_redirect(newurl)
        except Exception:
            if fp is not None:
                fp.close()
            raise
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.remove_header("If-none-match")
            redirected.remove_header("If-modified-since")
        return redirected


def fetch_url(
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    response_metadata: dict[str, str] | None = None,
    allow_redirects: bool = True,
    truncate: bool = False,
    *,
    _validator: Callable[[str], None] | None = None,
    _redirect_handler: Callable[[bool], urllib.request.HTTPRedirectHandler] | None = None,
    _user_agent: str | None = None,
) -> bytes:
    """Read one public URL. truncate returns the first max_bytes of a longer body instead of refusing it."""
    (_validator or validate_public_http_url)(url)
    request_headers = {
        "User-Agent": http_user_agent() if _user_agent is None else _user_agent,
        "Accept-Encoding": "gzip",
    }
    request_headers.update(headers or {})
    request = urllib.request.Request(url, headers=request_headers, data=data)
    macos_ca = Path("/etc/ssl/cert.pem")
    context = ssl.create_default_context(cafile=macos_ca if macos_ca.exists() else None)
    handler = (_redirect_handler or PublicRedirectHandler)(allow_redirects)
    opener = urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=context))
    try:
        response = opener.open(request, timeout=15)
    except urllib.error.HTTPError as exc:
        try:
            if exc.code == 304 and response_metadata is not None:
                response_metadata.update(http_response_metadata(exc.headers, exc.geturl() != url))
                raise SourceNotModified from None
            raise
        finally:
            exc.close()
    with response:
        final_url=getattr(response,'geturl',lambda:url)()
        metadata = http_response_metadata(response.headers, final_url != url) if response_metadata is not None else {}
        if response_metadata is not None and final_url!=url:
            metadata['response_url']=safe_response_url(final_url)
        length = response.headers.get("Content-Length")
        if length and length.isdecimal() and int(length) > max_bytes and not truncate:
            raise ValueError(f"response exceeds {max_bytes // (1024 * 1024)} MiB limit")
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        payload = response.read(max_bytes + 1)
    compressed_body = encoding in {"gzip", "x-gzip"} or (encoding in {"", "identity"} and payload.startswith(b"\x1f\x8b"))
    if len(payload) > max_bytes and (compressed_body or not truncate):
        raise ValueError(f"response exceeds {max_bytes // (1024 * 1024)} MiB limit")
    # Some feed CDNs omit Content-Encoding despite sending a gzip stream.
    if compressed_body:
        with gzip.GzipFile(fileobj=io.BytesIO(payload), mode="rb") as compressed:
            payload = compressed.read(max_bytes + 1)
        if len(payload) > max_bytes and not truncate:
            raise ValueError(f"decompressed response exceeds {max_bytes // (1024 * 1024)} MiB limit")
    elif encoding not in {"", "identity"}:
        raise ValueError(f"unsupported HTTP content encoding: {encoding}")
    if response_metadata is not None:
        response_metadata.update(metadata)
    return payload[:max_bytes]
