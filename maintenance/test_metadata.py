"""Offline tests. All socket creation and name resolution are replaced."""

import io
import socket
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image, PngImagePlugin

if __package__:
    from . import metadata
else:
    import metadata


def icon_bytes(fmt="PNG", size=(144, 144)):
    extra = PngImagePlugin.PngInfo()
    extra.add_text("Comment", "untrusted text")
    out = io.BytesIO()
    Image.new("RGBA", size, (10, 20, 30, 200)).save(out, fmt, pnginfo=extra)
    return out.getvalue()


def reply(body=b"", status=200, mime="text/html", location=None):
    headers = [f"HTTP/1.1 {status} Test", f"Content-Type: {mime}", f"Content-Length: {len(body)}"]
    if location:
        headers.append("Location: " + location)
    sock = MagicMock()
    sock.makefile.return_value = io.BytesIO(("\r\n".join(headers) + "\r\n\r\n").encode() + body)
    return sock


def answers(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.resolve = self.enterContext(patch.object(metadata.socket, "getaddrinfo"))
        self.resolve.return_value = answers("1.1.1.1")
        self.socket = self.enterContext(patch.object(metadata.socket, "socket"))
        self.tls = self.enterContext(patch.object(metadata._TLS, "wrap_socket"))
        self.tls.side_effect = lambda sock, **kw: sock

    def test_declaration_redirect_base_and_tls(self):
        first = reply(status=302, location="https://site.example/page/index.html")
        page = reply("""
            <head><base href="../assets/">
            <title>   我的  &amp;  文档  </title>
            <meta name="description" content="示例  页面">
            <link rel="shortcut icon" href="logo.png">
            </head>""".encode())
        icon = reply(icon_bytes(), mime="image/png")
        self.socket.side_effect = [first, page, icon]
        result = metadata.collect("https://example.org/入口?a=b%20c&d=5#abc")
        self.assertEqual(result["title"], "我的 & 文档")
        self.assertEqual(result["description"], "示例 页面")
        self.assertFalse(result["retry"])
        self.assertNotIn(b"untrusted text", result["icon"])
        with Image.open(io.BytesIO(result["icon"])) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (96, 96))
        self.assertEqual(self.resolve.call_count, 3)
        self.assertEqual(self.tls.call_args.kwargs["server_hostname"], "site.example")
        first.connect.assert_called_once_with(("1.1.1.1", 443))
        self.assertIn(b"GET /%E5%85%A5%E5%8F%A3?a=b%20c&d=5 HTTP/1.1", first.sendall.call_args.args[0])
        request = icon.sendall.call_args.args[0]
        self.assertIn(b"GET /assets/logo.png ", request)
        self.assertIn(b"Host: site.example", request)
        for forbidden in (b"Referer:", b"Authorization:", b"Cookie:", b"a=b"):
            self.assertNotIn(forbidden, request)

    def test_charset_opengraph_and_fallback(self):
        page = reply(('<meta charset="gbk"><meta property="og:title" content="文档">'
                      '<meta property="og:description" content="使用手册">'
                      '<link rel="icon" href="data:image/png,xyz">'
                      '<link rel="icon" href="/wrong.png">').encode("gbk"))
        fallback = reply(icon_bytes("ICO"), mime="image/x-icon")
        self.socket.side_effect = [page, reply(b"<svg></svg>", mime="image/svg+xml"), fallback]
        result = metadata.collect("http://example.org/doc?private=test")
        self.assertEqual(result["title"], "文档")
        self.assertEqual(result["description"], "使用手册")
        self.assertTrue(result["icon"].startswith(b"\x89PNG"))
        self.assertIn(b"GET /favicon.ico ", fallback.sendall.call_args.args[0])
        self.tls.assert_not_called()

    def test_block_non_public_addresses(self):
        for invalid in ("0.0.0.0", "127.0.0.1", "10.0.0.1", "172.16.1.2", "192.168.1.2",
                        "169.254.169.254", "168.63.129.16", "100.64.0.1", "224.0.0.1",
                        "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "64:ff9b::a00:1",
                        "2002:a00:1::1", "2001::1", "ff02::1"):
            self.assertFalse(metadata._public(invalid), invalid)
        self.assertTrue(metadata._public("2606:4700:4700::1111"))
        self.resolve.return_value = answers("1.1.1.1", "127.0.0.1")
        self.assertFalse(metadata.collect("https://example.org/")["retry"])
        self.socket.assert_not_called()

    def test_bad_urls_rejected_before_dns(self):
        for url in ("file:///etc/passwd", "data:text/html,hi", "ftp://example.org/a",
                    "http://example.org:8080/", "https://example.org:0/", "https://u:p@example.org/",
                    "http://example.org/\nfoo", "http://[fe80::1%25eth0]", "http://localhost/"):
            self.assertIsNone(metadata.collect(url)["icon"])
        self.resolve.assert_not_called()

    def test_redirect_rechecks_dns(self):
        self.resolve.side_effect = [answers("1.1.1.1"), answers("127.0.0.1")]
        self.socket.side_effect = [reply(status=301, location="/elsewhere")]
        result = metadata.collect("https://example.org/")
        self.assertFalse(result["retry"])
        self.assertEqual(self.resolve.call_count, 2)
        self.assertEqual(self.socket.call_count, 1)

    def test_icon_redirect_cannot_reach_internal_services(self):
        self.resolve.side_effect = [answers("1.1.1.1"), answers("1.1.1.1"), answers("10.1.1.1")]
        self.socket.side_effect = [reply(b"<title>Test</title>"), reply(status=307, location="http://internal.example/")]
        result = metadata.collect("https://example.org/")
        self.assertIsNone(result["icon"])
        self.assertEqual(result["title"], "Test")
        self.assertEqual(self.socket.call_count, 2)

    def test_bounded_bodies_and_pixels(self):
        self.socket.side_effect = [
            reply(b" " * metadata._HTML_LIMIT + b"<title>ignored</title>"),
            reply(icon_bytes() + b" " * metadata._ICON_LIMIT, mime="image/png"),
        ]
        result = metadata.collect("https://example.org/")
        self.assertEqual(result["title"], "")
        self.assertIsNone(result["icon"])
        self.assertIsNone(metadata._png(icon_bytes(size=(1537, 10))))

    def test_retry_on_transient_failures_but_keep_partial_data(self):
        self.socket.side_effect = [reply(status=503), reply(icon_bytes())]
        result = metadata.collect("https://example.org/")
        self.assertTrue(result["retry"])
        self.assertTrue(result["icon"])
        self.socket.side_effect = [reply(b"<title>Saved</title>"), reply(status=429)]
        result = metadata.collect("https://example.org/")
        self.assertTrue(result["retry"])
        self.assertEqual(result["title"], "Saved")
        self.socket.side_effect = [reply(status=404), reply(status=404)]
        self.assertFalse(metadata.collect("https://example.org/")["retry"])

    def test_deadline_includes_dns(self):
        release = threading.Event()
        stopped = threading.Event()

        def slow_resolve(*args, **kwargs):
            release.wait(2)
            stopped.set()
            return answers("127.0.0.1")

        self.resolve.side_effect = slow_resolve
        start = time.monotonic()
        try:
            self.assertTrue(metadata.collect("https://example.org/", timeout=0.05)["retry"])
            self.assertLess(time.monotonic() - start, 1)
        finally:
            release.set()
            self.assertTrue(stopped.wait(1))


if __name__ == "__main__":
    unittest.main()
