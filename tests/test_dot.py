"""Offline tests. Never use a real portal credential or connection."""

from contextlib import redirect_stdout
import io
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from scripts import dot


SECRET = "fixture-dot-token-never-print"


class TestDot(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"MYPORTAL_DOT_TOKEN": SECRET}))
        self.enterContext(patch.object(dot, "HOST", "portal.example.invalid"))
        self.connection = self.enterContext(patch.object(dot.http.client, "HTTPSConnection"))
        self.client = self.connection.return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.headers.get_content_type.return_value = "application/json"
        self.response.read.return_value = b'{"bookmarks":[]}'

    def cli(self, *args, raw=b""):
        output = io.StringIO()
        stdin = MagicMock(buffer=io.BytesIO(raw))
        with patch.object(sys, "argv", ["dot.py", *args]), patch.object(sys, "stdin", stdin), redirect_stdout(output):
            dot.main()
        self.assertNotIn(SECRET, output.getvalue())
        return json.loads(output.getvalue())

    def test_cli_routes_and_bearer(self):
        for args, verb, path, payload in [
            (["list"], "GET", "pending", None),
            (["history"], "GET", "history", None),
            (["restore", "a" * 32], "POST", "batches/" + "a" * 32 + "/restore", {}),
            (["create-category", "课程"], "POST", "categories", {"name": "课程"}),
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args), {"bookmarks": []})
                self.connection.assert_called_with("portal.example.invalid", timeout=20)
                method, target, body, headers = self.client.request.call_args.args
                self.assertEqual((method, target), (verb, "/portal-api/v1/" + path))
                self.assertEqual(headers["Authorization"], "Bearer " + SECRET)
                self.assertEqual(json.loads(body) if body else None, payload)

    def test_apply_stdin(self):
        changes = [{"id": 5, "version": 2, "category_id": 3, "title": "课程", "description": "复习"}]
        for doc in (changes, {"changes": changes}):
            self.cli("apply", raw=dot.encode(doc).encode())
            method, target, body, _ = self.client.request.call_args.args
            self.assertEqual((method, target), ("POST", "/portal-api/v1/batch"))
            self.assertEqual(json.loads(body), {"changes": changes})

    def test_no_arbitrary_paths_payloads_or_duplicate_bookmarks(self):
        base = {"id": 3, "version": 1}
        for name, args in [
            ("portal_pending", {"url": "https://example.org"}),
            ("portal_restore", {"batch_id": "../../secrets"}),
            ("portal_restore", {"batch_id": "abc?x=1"}),
            ("portal_create_category", {"name": " "}),
            ("portal_create_category", {"name": "a" * 41}),
            ("portal_apply", {"changes": []}),
            ("portal_apply", {"changes": [{**base, "title": "a" * 201}]}),
            ("portal_apply", {"changes": [{**base, "version": 0}]}),
            ("portal_apply", {"changes": [{"id": i, "version": 1} for i in range(1, 32)]}),
            ("portal_apply", {"changes": [base, base]}),
            ("portal_apply", {"changes": [{**base, "category_id": True}]}),
            ("portal_apply", {"changes": [{**base, "private": False}]}),
            ("portal_apply", {"changes": [{"id": 3, "title": "X"}]}),
            ("portal_apply", {"changes": [{**base, "url": "https://example.org"}]}),
        ]:
            with self.subTest(name=name, args=args), self.assertRaises(dot.PortalError):
                dot.invoke(name, args)
        self.connection.assert_not_called()

    def test_redirects_and_errors_never_echo_credentials_or_retry(self):
        self.response.read.return_value = json.dumps({"echo": SECRET}).encode()
        for code in (200, 301, 302, 307, 308, 401, 403, 409, 500):
            self.response.status = code
            self.client.request.reset_mock()
            with self.assertRaises(dot.PortalError) as ctx:
                dot.invoke("portal_history", {})
            self.assertNotIn(SECRET, str(ctx.exception))
            self.client.request.assert_called_once()
        self.client.request.side_effect = TimeoutError(SECRET)
        with self.assertRaises(dot.PortalError) as ctx:
            dot.invoke("portal_pending", {})
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_token_source_and_header_validation(self):
        with patch.object(dot, "TOKEN_FILE") as path:
            self.assertEqual(dot.token(), SECRET)
            path.read_text.assert_not_called()
            del os.environ["MYPORTAL_DOT_TOKEN"]
            path.read_text.return_value = SECRET + "\n"
            self.assertEqual(dot.token(), SECRET)
            path.read_text.return_value = SECRET + "\nInjected: header"
            with self.assertRaises(dot.PortalError):
                dot.invoke("portal_pending", {})
            self.connection.assert_not_called()

    def exchange(self, messages):
        stream = io.BytesIO(b"".join((dot.encode({"jsonrpc": "2.0", **m}) + "\n").encode() for m in messages))
        output = io.BytesIO()
        dot.serve(stream, output)
        self.assertNotIn(SECRET.encode(), output.getvalue())
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_stdio_legacy(self):
        results = self.exchange([
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"method": "tools/call", "params": {"name": "portal_restore", "arguments": {"batch_id": "1"}}},
            {"id": 3, "method": "tools/call", "params": {"name": "portal_pending"}},
            {"id": 4, "method": "tools/call", "params": {"name": "portal_apply", "arguments": {}}},
            {"id": 5, "method": "tools/call", "params": {"name": "shell"}},
        ])
        self.assertEqual(len(results), 5)
        self.assertEqual(results[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(results[1]["result"]["tools"]), 5)
        self.assertFalse(results[2]["result"]["isError"])
        self.assertTrue(results[3]["result"]["isError"])
        self.assertEqual(results[4]["error"]["code"], -32602)
        self.client.request.assert_called_once()

    def test_stdio_discovery(self):
        meta = {dot.META + "protocolVersion": "2026-07-28", dot.META + "clientCapabilities": {}}
        bad = {**meta, dot.META + "protocolVersion": "2099-01-01"}
        results = self.exchange([
            {"id": 1, "method": "server/discover", "params": {"_meta": meta}},
            {"id": 2, "method": "tools/call", "params": {"_meta": meta, "name": "portal_history"}},
            {"id": 3, "method": "tools/call", "params": {"_meta": bad, "name": "portal_history"}},
        ])
        self.assertIn("2026-07-28", results[0]["result"]["supportedVersions"])
        self.assertEqual(results[1]["result"]["resultType"], "complete")
        self.assertEqual(results[2]["error"]["code"], -32022)
        self.client.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
