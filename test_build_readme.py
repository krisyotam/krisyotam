import io
import ssl
import unittest
import urllib.error
import urllib.request
import urllib.response
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

import build_readme


class SupportedContext(ssl.SSLContext):
    """Model the documented Python 3.15 API on older test interpreters."""

    def set_groups(self, groups):
        self.groups = groups

    def set_alpn_protocols(self, protocols):
        self.alpn = protocols
        super().set_alpn_protocols(protocols)


class FeedTests(unittest.TestCase):
    def setUp(self):
        # Inject the context and proxy discovery before constructing an opener.
        # No ambient trust files, credentials, proxies or sockets are used.
        self.context = SupportedContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context_patch = patch(
            "build_readme.ssl.create_default_context", return_value=self.context
        )
        self.context_patch.start()
        self.addCleanup(self.context_patch.stop)
        self.proxy_patch = patch("urllib.request.getproxies", return_value={})
        self.proxy_patch.start()
        self.addCleanup(self.proxy_patch.stop)
        self.network_patch = patch(
            "socket.create_connection", side_effect=AssertionError("Network forbidden")
        )
        self.network_patch.start()
        self.addCleanup(self.network_patch.stop)

    def test_verified_tls13_hybrid_only_policy(self):
        context = build_readme.feed_tls_context()
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_3)
        self.assertEqual(context.groups, "X25519MLKEM768")
        self.assertEqual(context.alpn, ["http/1.1"])
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_missing_group_api_fails_before_request(self):
        legacy = SimpleNamespace(set_alpn_protocols=Mock())
        with patch("build_readme.ssl.create_default_context", return_value=legacy):
            with patch("urllib.request.build_opener") as opener:
                with self.assertRaisesRegex(RuntimeError, "Python 3.15"):
                    build_readme.fetch_json(build_readme.ESSAYS_URL)
                opener.assert_not_called()

    def test_unsupported_group_fails_before_request_without_retry(self):
        for error in (ssl.SSLError("unrecognized group"), ValueError("group"),
                      NotImplementedError("group")):
            with self.subTest(error=type(error).__name__):
                with patch.object(self.context, "set_groups", side_effect=error) as groups:
                    with patch("urllib.request.build_opener") as opener:
                        with self.assertRaisesRegex(RuntimeError, "X25519MLKEM768"):
                            build_readme.fetch_json(build_readme.BLOG_URL)
                        groups.assert_called_once_with("X25519MLKEM768")
                        opener.assert_not_called()

    def memory_fetch(self, responses, url=build_readme.ESSAYS_URL):
        calls = []

        class MemoryHTTPSHandler(urllib.request.HTTPSHandler):
            def https_open(handler, req):
                calls.append((req, handler._context))
                status, location, body = responses[len(calls) - 1]
                headers = Message()
                if location:
                    headers["Location"] = location
                response = urllib.response.addinfourl(
                    io.BytesIO(body), headers, req.full_url, status
                )
                response.msg = "Fixture response"
                return response

        with patch("urllib.request.HTTPSHandler", MemoryHTTPSHandler):
            result = build_readme.fetch_json(url)
        return result, calls

    def test_all_feeds_preserve_json_and_get_requests(self):
        fixtures = [
            (build_readme.ESSAYS_URL, b'{"essays": [{"title": "Essay"}]}',
             [{"title": "Essay"}]),
            (build_readme.BLOG_URL, b'[{"title": "Blog"}]', [{"title": "Blog"}]),
            (build_readme.TIL_URL, b'[]', []),
        ]
        for url, body, expected in fixtures:
            with self.subTest(url=url):
                result, calls = self.memory_fetch([(200, None, body)], url)
                self.assertEqual(result, expected)
                self.assertEqual(len(calls), 1)
                req, context = calls[0]
                self.assertEqual(req.full_url, url)
                self.assertEqual(req.get_method(), "GET")
                self.assertIsNone(req.data)
                self.assertIs(context, self.context)

    def test_https_redirect_reuses_strict_context(self):
        result, calls = self.memory_fetch([
            (302, "/api/new", b""), (200, None, b'["redirected"]')
        ])
        self.assertEqual(result, ["redirected"])
        self.assertEqual(calls[1][0].full_url, "https://krisyotam.com/api/new")
        self.assertTrue(all(context is self.context for _, context in calls))

    def test_non_https_urls_and_redirects_rejected(self):
        for url in ("http://example.invalid/feed", "file:///fixture", "ftp://example.invalid/feed"):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "HTTPS"):
                    build_readme.fetch_json(url)
                with self.assertRaises(urllib.error.URLError):
                    self.memory_fetch([(302, url, b"")])

    def test_fetch_errors_propagate_without_classical_retry(self):
        for error in (ssl.SSLError("no shared group"),
                      ssl.SSLCertVerificationError("certificate verify failed"),
                      urllib.error.URLError("fixture connection failure")):
            with self.subTest(error=type(error).__name__):
                opener = Mock()
                opener.open.side_effect = error
                with patch("urllib.request.build_opener", return_value=opener):
                    with self.assertRaises(type(error)):
                        build_readme.fetch_json(build_readme.ESSAYS_URL)
                self.assertEqual(opener.open.call_count, 1)

    def test_invalid_json_is_not_empty_feed(self):
        with self.assertRaises(ValueError):
            self.memory_fetch([(200, None, b"not json")])

    def test_failed_feed_preserves_readme_at_each_position(self):
        for position in range(3):
            with self.subTest(position=position):
                results = [[]] * position + [urllib.error.URLError("fixture TLS failure")]
                with patch("build_readme.fetch_json", side_effect=results):
                    with patch("build_readme.pathlib.Path") as readme:
                        with self.assertRaises(urllib.error.URLError):
                            build_readme.main()
                        readme.assert_not_called()

    def test_successful_main_preserves_section_rendering(self):
        content = "\n".join(
            f"<!-- {marker} starts -->\nold\n<!-- {marker} ends -->"
            for marker in ("essays", "blog", "til")
        )
        readme = Mock()
        readme.read_text.return_value = content
        with patch("build_readme.fetch_json", return_value=[]):
            with patch("build_readme.pathlib.Path", return_value=readme):
                with patch("builtins.print"):
                    build_readme.main()
        output = readme.write_text.call_args.args[0]
        self.assertEqual(output.count("*Nothing yet.*"), 3)
        self.assertNotIn("\nold\n", output)


if __name__ == "__main__":
    unittest.main()
