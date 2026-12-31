"""Shared HTTP policy/facade regressions without live sites or accounts."""

from contextlib import ExitStack
import gzip
import os
import io
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import unittest
from unittest import mock
import urllib.error
import urllib.request

import dashboard
import http_client
from test_http_cache import headers, response


URL = "https://fixture.invalid/image"


class HTTPClientTests(unittest.TestCase):
    def invoke(self, fetch, result, *, error=False, **options):
        opener = mock.Mock()
        if error:
            opener.open.side_effect = result
        else:
            opener.open.return_value = result
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(http_client, "validate_public_http_url"))
            stack.enter_context(mock.patch.object(dashboard, "validate_public_http_url"))
            stack.enter_context(mock.patch.object(http_client.urllib.request, "build_opener", return_value=opener))
            value = fetch(URL, **options)
        return value, opener

    def test_policy_helpers_exception_and_limits_have_one_shared_definition(self):
        for name in ("http_user_agent", "safe_http_validator", "http_response_metadata", "validate_public_http_url", "SourceNotModified"):
            self.assertIs(getattr(dashboard, name), getattr(http_client, name))
        self.assertEqual(dashboard.MAX_RESPONSE_BYTES, http_client.MAX_RESPONSE_BYTES)
        self.assertTrue(issubclass(dashboard.PublicRedirectHandler, http_client.PublicRedirectHandler))

    def test_facade_delegates_body_headers_limits_and_legacy_override_points(self):
        supplied_headers, metadata = {"User-Agent": "Override/1"}, {}
        with mock.patch.object(http_client, "fetch_url", return_value=b"binary") as fetch, \
                mock.patch.object(dashboard, "http_user_agent", return_value="Facade/1"):
            self.assertEqual(dashboard.fetch_url(URL, headers=supplied_headers, data=b"request", max_bytes=123,
                                               response_metadata=metadata, allow_redirects=False), b"binary")
        fetch.assert_called_once_with(URL, headers=supplied_headers, data=b"request", max_bytes=123,
            response_metadata=metadata, allow_redirects=False, _validator=dashboard.validate_public_http_url,
            _redirect_handler=dashboard.PublicRedirectHandler, _user_agent="Facade/1")
        self.assertIs(fetch.call_args.kwargs["headers"], supplied_headers)
        self.assertIs(fetch.call_args.kwargs["response_metadata"], metadata)

    def test_both_paths_preserve_binary_and_explicit_header_overrides(self):
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            with self.subTest(path=fetch.__module__):
                result = response(b"\x00\xff\x80\x00", url=URL)
                body, opener = self.invoke(fetch, result, headers={"User-Agent": "Requested/1"})
                self.assertEqual(body, b"\x00\xff\x80\x00")
                self.assertTrue(result.closed)
                request = opener.open.call_args.args[0]
                self.assertEqual(request.get_header("User-agent"), "Requested/1")
                self.assertEqual(request.get_header("Accept-encoding"), "gzip")
                self.assertEqual(opener.open.call_args.kwargs, {"timeout": 15})

    def test_both_paths_keep_gzip_with_and_without_content_encoding(self):
        binary = b"\x00\xffgenerated-binary-body" * 100
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            for encoding in ("gzip", "x-gzip", "", "identity"):
                with self.subTest(path=fetch.__module__, encoding=encoding):
                    body, _ = self.invoke(fetch, response(gzip.compress(binary), Content_Encoding=encoding, url=URL))
                    self.assertEqual(body, binary)

    def test_both_paths_enforce_declared_wire_and_decompressed_caps(self):
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            for kind in ("declared", "wire", "expanded"):
                result = (response(b"body", Content_Length="101", url=URL) if kind == "declared" else
                          response(b"x" * 101, url=URL) if kind == "wire" else
                          response(gzip.compress(b"x" * 101), Content_Encoding="gzip", url=URL))
                if kind == "declared":
                    result.read = mock.Mock(side_effect=AssertionError("oversize body was read"))
                with self.subTest(path=fetch.__module__, kind=kind), self.assertRaisesRegex(ValueError, "limit"):
                    self.invoke(fetch, result, max_bytes=100)
                self.assertTrue(result.closed)

    def test_truncate_returns_the_start_of_a_long_body_within_the_same_cap(self):
        body = b"ab" * 100
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            for result in (response(body, Content_Length="200", url=URL), response(body, url=URL),
                           response(gzip.compress(body), Content_Encoding="gzip", url=URL)):
                with self.subTest(path=fetch.__module__):
                    self.assertEqual(self.invoke(fetch, result, max_bytes=150, truncate=True)[0], body[:150])
            # Half a gzip stream cannot be read, so its own size limit still holds.
            packed = gzip.compress(os.urandom(300))
            with self.assertRaisesRegex(ValueError, "limit"):
                self.invoke(fetch, response(packed, Content_Encoding="gzip", url=URL), max_bytes=150, truncate=True)

    def test_both_paths_reject_unsupported_encoding_and_do_not_publish_metadata(self):
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            metadata, result = {}, response(b"body", Content_Encoding="unsupported", ETag='"new"', url=URL)
            with self.subTest(path=fetch.__module__), self.assertRaisesRegex(ValueError, "unsupported HTTP content encoding"):
                self.invoke(fetch, result, response_metadata=metadata)
            self.assertEqual(metadata, {})
            self.assertTrue(result.closed)

    def test_both_paths_publish_validators_only_after_complete_success(self):
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            metadata = {}
            body, _ = self.invoke(fetch, response(b"body", ETag='"new"', Vary="Accept-Encoding", url=URL), response_metadata=metadata)
            self.assertEqual(body, b"body")
            self.assertEqual((metadata["etag"], metadata["reusable"]), ('"new"', "1"))
            failed = {}
            with self.assertRaises(ValueError):
                self.invoke(fetch, response(b"x" * 101, ETag='"wrong"', url=URL), max_bytes=100, response_metadata=failed)
            self.assertEqual(failed, {})

    def test_both_paths_share_304_exception_and_close_error_responses(self):
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            for status in (304, 404):
                stream, metadata = io.BytesIO(b"error"), {}
                result = urllib.error.HTTPError(URL, status, "controlled error", headers(ETag='"kept"'), stream)
                expected = dashboard.SourceNotModified if status == 304 else urllib.error.HTTPError
                with self.subTest(path=fetch.__module__, status=status), self.assertRaises(expected):
                    self.invoke(fetch, result, error=True, response_metadata=metadata)
                self.assertTrue(stream.closed)
                self.assertEqual(metadata.get("etag"), '"kept"' if status == 304 else None)

    def test_guards_reject_private_numeric_and_mixed_dns_addresses_before_open(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
                   (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        for fetch in (dashboard.fetch_url, http_client.fetch_url):
            for url in ("http://127.0.0.1/x", "http://[::1]/x", "http://169.254.169.254/x", URL, "file:///none"):
                with self.subTest(path=fetch.__module__, url=url), \
                        mock.patch.object(http_client.socket, "getaddrinfo", return_value=answers), \
                        mock.patch.object(http_client.urllib.request, "build_opener", side_effect=AssertionError("opened unsafe URL")), \
                        self.assertRaisesRegex(ValueError, "non-public|HTTP"):
                    fetch(url)

    def test_both_redirect_handlers_strip_validators_and_still_guard_each_target(self):
        for kind, module in ((http_client.PublicRedirectHandler, http_client), (dashboard.PublicRedirectHandler, dashboard)):
            handler = kind()
            request = urllib.request.Request(URL, headers={"If-None-Match": '"one"', "If-Modified-Since": "old", "Accept-Encoding": "gzip"})
            with mock.patch.object(module, "validate_public_http_url") as validate:
                redirected = handler.redirect_request(request, None, 302, "Moved", {}, "https://other.invalid/new")
            validate.assert_called_once_with("https://other.invalid/new")
            self.assertIsNone(redirected.get_header("If-none-match"))
            self.assertIsNone(redirected.get_header("If-modified-since"))
            self.assertEqual(redirected.get_header("Accept-encoding"), "gzip")
            rejected = io.BytesIO(b"upstream redirect body")
            with self.assertRaisesRegex(ValueError, "non-public"):
                handler.redirect_request(request, rejected, 302, "Moved", {}, "http://127.0.0.1/private")
            self.assertTrue(rejected.closed)
            stream = io.BytesIO(b"blocked redirect")
            with self.assertRaisesRegex(ValueError, "does not allow redirects"):
                kind(False).redirect_request(request, stream, 302, "Moved", {}, "https://other.invalid/new")
            self.assertTrue(stream.closed)

    def test_tls_uses_verified_default_context_and_existing_platform_ca_choice(self):
        for exists in (False, True):
            path = mock.Mock()
            path.exists.return_value = exists
            context = ssl.create_default_context()
            opener = mock.Mock()
            opener.open.return_value = response(b"body", url=URL)
            with mock.patch.object(http_client, "validate_public_http_url"), \
                    mock.patch.object(http_client, "Path", return_value=path), \
                    mock.patch.object(http_client.ssl, "create_default_context", return_value=context) as create, \
                    mock.patch.object(http_client.urllib.request, "build_opener", return_value=opener):
                self.assertEqual(http_client.fetch_url(URL), b"body")
            create.assert_called_once_with(cafile=path if exists else None)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)

    def test_image_child_cannot_import_dashboard_ui_database_or_feed_modules(self):
        forbidden = ["dashboard", "curses", "sqlite3", "cache_backend", "feed_sources", "finance_sources",
                     "queue_store", "queue_search", "item_store", "rss_sources", "source_groups"]
        code = f'''import builtins,json,sys
original = builtins.__import__
forbidden = set({forbidden!r})
def guarded(name,*args,**kwargs):
    if name.split('.')[0] in forbidden:
        raise AssertionError('image worker imported application state: '+name)
    return original(name,*args,**kwargs)
builtins.__import__ = guarded
import http_client,image_http,io
from types import SimpleNamespace
response = io.BytesIO(b'GENERATED_BINARY_BODY')
response.headers = {{}}
response.geturl = lambda:'https://fixture.invalid/image'
opener = SimpleNamespace(open=lambda *args,**kwargs:response)
http_client.validate_public_http_url = lambda url:None
http_client.urllib.request.build_opener = lambda *args:opener
incoming = io.BytesIO(json.dumps({{'url':'https://fixture.invalid/image','user_agent':'ImportGuard/1'}}).encode())
output = io.BytesIO()
real_stdin,real_stdout = sys.stdin,sys.stdout
sys.stdin,sys.stdout = SimpleNamespace(buffer=incoming),SimpleNamespace(buffer=output)
try:
    image_http.main()
finally:
    sys.stdin,sys.stdout = real_stdin,real_stdout
assert output.getvalue() == b'GENERATED_BINARY_BODY' and response.closed
assert not set(sys.modules) & forbidden
print(json.dumps({{'application_imports':[], 'shared_client':image_http.fetch_url.__module__}}))
'''
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(dashboard.__file__).parent,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"application_imports": [], "shared_client": "http_client"})


if __name__ == "__main__":
    unittest.main()
