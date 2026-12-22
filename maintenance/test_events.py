"""Offline MCP Events tests. Never open a credential, network connection or production DB."""
import base64
from datetime import datetime
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
with patch.dict(os.environ, {"PORTAL_EVENTS_WORKER": "0"}):
    import events
    import store

TOKEN = "test-only-admin-token"
KEY = b"a" * 32
URL = "https://hooks.chatgpt.com/receiver/test?token=fixture"
PATH = "/portal-api/v1/events"


def params(*, key=KEY, url=URL, **extra):
    delivery = {"mode": "webhook", "url": url}
    if key is not None:
        delivery["secret"] = "whsec_" + base64.b64encode(key).decode()
    return {"name": "bookmark.created", "arguments": {}, "delivery": delivery, **extra}


def wire(sock):
    raw = b"".join(call.args[0] for call in sock.sendall.call_args_list)
    head, body = raw.split(b"\r\n\r\n", 1)
    first, *fields = head.decode().split("\r\n")
    return first, dict(line.split(": ", 1) for line in fields), body


def response(status=200, body=b""):
    sock = MagicMock()

    def answer(*args, **kwargs):
        payload = body
        if body is None:
            challenge = json.loads(wire(sock)[2])["challenge"]
            payload = json.dumps({"challenge": challenge}).encode()
        head = (f"HTTP/1.1 {status} Test\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\nLocation: https://chatgpt.com/elsewhere\r\n\r\n")
        return io.BytesIO(head.encode() + payload)

    sock.makefile.side_effect = answer
    return sock


class Events(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "fixture.db"
        self.enterContext(patch.object(store, "DB", str(path)))
        c = sqlite3.connect(path)
        c.executescript("""
          CREATE TABLE on_links(id INTEGER PRIMARY KEY, add_time TEXT, url TEXT, title TEXT);
          CREATE TABLE portal_meta(id INTEGER PRIMARY KEY, status TEXT, fetch_status TEXT);
        """)
        c.close()
        events.init()
        self.enterContext(patch.dict(events.app.config, TESTING=True))
        self.client = events.app.test_client()
        self.verifier = self.enterContext(patch.object(events, "VERIFIER")).read_text
        self.verifier.return_value = hashlib.sha256(TOKEN.encode()).hexdigest() + "\n"
        self.clock = self.enterContext(patch.object(events.time, "time", return_value=1_800_000_000))
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo"))
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
        self.socket = self.enterContext(patch.object(socket, "socket"))
        self.tls = self.enterContext(patch.object(events.metadata._TLS, "wrap_socket"))
        self.tls.side_effect = lambda sock, **kwargs: sock
        self.handshake = response(body=None)
        self.socket.side_effect = [self.handshake]

    def rpc(self, method, data=None):
        r = self.client.post(PATH, json={"method": "events/" + method, "params": data or {}},
                             headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(r.status_code, 200, r.json)
        for forbidden in [TOKEN, URL, "whsec_", "fixture", "user-only"]:
            self.assertNotIn(forbidden, r.get_data(as_text=True))
        return r.json

    def add(self, fetch="ok", status="pending"):
        with store.transaction() as c:
            ident = c.execute("INSERT INTO on_links(add_time,url,title) VALUES(?,?,?)",
                              (int(self.clock.return_value), "https://user-only.example/", "user-only")).lastrowid
            c.execute("INSERT INTO portal_meta VALUES(?,?,?)", (ident, status, fetch))
        return ident

    def signed(self, sock, sid, keys):
        method, headers, body = wire(sock)
        self.assertEqual(method, "POST /receiver/test?token=fixture HTTP/1.1")
        self.assertEqual(headers["Host"], "hooks.chatgpt.com")
        self.assertEqual(headers["X-MCP-Subscription-Id"], sid)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertFalse({"Cookie", "Authorization"} & headers.keys())
        sock.connect.assert_called_once_with(("1.1.1.1", 443))
        prefix = headers["webhook-id"] + "." + headers["webhook-timestamp"] + "."
        expected = ["v1," + base64.b64encode(hmac.new(k, prefix.encode() + body, hashlib.sha256).digest()).decode()
                    for k in keys]
        self.assertEqual(headers["webhook-signature"].split(), expected)
        self.assertNotIn(b"user-only", body)
        return headers, json.loads(body)

    def test_auth_and_loopback(self):
        self.assertIsNone(events._thread)
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/health", environ_base={"REMOTE_ADDR": "192.0.2.1"}).status_code, 403)
        for auth in ("", "Basic " + TOKEN, "Bearer wrong"):
            self.assertEqual(self.client.post(PATH, headers={"Authorization": auth, "Remote-User": "admin"}).status_code, 401)
        self.assertEqual(self.rpc("status"), {"result": {"active": 0}})
        self.assertEqual(self.rpc("other")["error"]["code"], -32601)
        for value in ["", "bad", self.verifier.return_value * 2]:
            self.verifier.return_value = value
            self.assertEqual(self.client.post(PATH, headers={"Authorization": "Bearer " + TOKEN}).status_code, 401)
        self.verifier.side_effect = OSError()
        self.assertFalse(events.step())
        self.socket.assert_not_called()

    def test_only_new_pending_terminal_and_no_replay(self):
        before = self.add()
        sub = self.rpc("subscribe", params(cursor=None, ttlMs=60_000))["result"]
        self.assertEqual(datetime.fromisoformat(sub["refreshBefore"]).timestamp(), self.clock.return_value + 60)
        self.assertIsNone(sub["cursor"])
        self.assertFalse(sub["truncated"])
        headers, body = self.signed(self.handshake, sub["id"], [KEY])
        self.assertEqual(set(body), {"type", "challenge"})
        self.assertEqual(body["type"], "verification")
        self.assertTrue(headers["webhook-id"].startswith("msg_verification_"))
        self.assertEqual(self.tls.call_args.kwargs["server_hostname"], "hooks.chatgpt.com")
        self.assertEqual(self.rpc("status"), {"result": {"active": 1}})
        slow = self.add("retry")
        self.add("queued")
        self.add(status="done")
        ready = self.add("failed")
        self.assertGreater(ready, before)
        refresh = self.rpc("subscribe", params())["result"]
        self.assertEqual(refresh["id"], sub["id"])
        self.socket.assert_called_once()
        a, b = response(204), response(202)
        self.socket.side_effect = [a, b]
        self.assertTrue(events.step())
        events.init()  # Receipts survive a restart.
        self.assertFalse(events.step())
        with store.transaction() as c:
            c.execute("UPDATE portal_meta SET fetch_status='ok' WHERE id=?", (slow,))
        self.assertTrue(events.step())
        for sock, ident in [(a, ready), (b, slow)]:
            h, event = self.signed(sock, sub["id"], [KEY])
            self.assertEqual(event, {"name": "bookmark.created", "eventId": h["webhook-id"],
                                     "timestamp": events.timestamp(self.clock.return_value * 1000),
                                     "data": {"bookmark_id": ident}, "cursor": None})
        self.assertEqual(self.dns.call_count, 3)
        self.assertFalse(events.step())

    def test_validation_and_dns(self):
        for url in ["http://chatgpt.com/", "https://example.org/", "https://openai.com.attacker.example/",
                    "https://evilopenai.com", "https://chatgpt.com:8443", "https://user@openai.com/",
                    "https://openai.com/#a", "https://127.0.0.1/", "https://[", "https://openai.com\\bad"]:
            self.assertEqual(self.rpc("subscribe", params(url=url))["error"]["code"], -32602)
        for p in [params(key=b"x"*23), params(key=b"x"*65), params(key=None), params(arguments={"a": 1}),
                  params(name="other"), params(ttlMs=-1), params(ttlMs=True), params(cursor="old")]:
            self.assertEqual(self.rpc("subscribe", p)["error"]["code"], -32602)
        self.dns.assert_not_called()
        self.dns.return_value.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)))
        self.assertEqual(self.rpc("subscribe", params())["error"]["code"], -32015)
        self.socket.assert_not_called()
        self.assertEqual(self.rpc("status")["result"]["active"], 0)

    def test_failed_callback_never_activates_or_redirects(self):
        self.socket.side_effect = [response(200, b'{"challenge":"fixture"}'), response(302), response(503),
                                   response(200, b"x"*5000), TimeoutError()]
        for reason in ["challenge_failed", "challenge_failed", "http_5xx", "challenge_failed", "timeout"]:
            error = self.rpc("subscribe", params())["error"]
            self.assertEqual(error["code"], -32015)
            self.assertEqual(error["data"], {"reason": reason})
            self.assertEqual(self.rpc("status")["result"]["active"], 0)
        self.assertEqual(self.socket.call_count, 5)

    def test_transient_retry_fresh_signatures_and_secret_rotation(self):
        sid = self.rpc("subscribe", params())["result"]["id"]
        self.add()
        first, second, last = response(429), response(200), response(200)
        self.socket.side_effect = [first, second, last]
        self.assertTrue(events.step())
        self.assertFalse(events.step())
        self.clock.return_value += 10
        new = b"b"*24
        self.assertEqual(self.rpc("subscribe", params(key=new))["result"]["id"], sid)
        self.assertTrue(events.step())
        h1, body1 = self.signed(first, sid, [KEY])
        h2, body2 = self.signed(second, sid, [new, KEY])
        self.assertEqual(body1, body2)
        self.assertNotEqual(h1["webhook-timestamp"], h2["webhook-timestamp"])
        self.clock.return_value += 301
        self.add()
        self.assertTrue(events.step())
        self.signed(last, sid, [new])

    def test_expiry_renewal_unsubscribe_and_revoke(self):
        sid = self.rpc("subscribe", params(ttlMs=1000))["result"]["id"]
        self.clock.return_value += 1
        self.add()
        self.assertEqual(self.rpc("status")["result"]["active"], 0)
        self.assertFalse(events.step())
        self.socket.side_effect = [response(body=None), response(body=None)]
        self.assertEqual(self.rpc("subscribe", params(ttlMs=None))["result"]["id"], sid)
        self.assertFalse(events.step())
        self.add()
        for _ in range(2):
            self.assertEqual(self.rpc("unsubscribe", params(key=None)), {"result": {}})
        self.assertFalse(events.step())
        self.rpc("subscribe", params())
        self.add()
        self.verifier.return_value = "b"*64
        self.assertFalse(events.step())
        with store.transaction(False) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM portal_event_subs").fetchone()[0], 0)

    def test_no_retry_for_redirect_or_permanent_responses_and_bound_transient_errors(self):
        self.rpc("subscribe", params())
        self.socket.side_effect = [response(310), response(410), response(413)] + [response(503) for _ in range(5)]
        for _ in range(3):
            self.add()
            self.assertTrue(events.step())
            self.clock.return_value += 300
            self.assertFalse(events.step())
        self.add()
        for _ in range(5):
            self.assertTrue(events.step())
            self.clock.return_value += 300
        self.assertFalse(events.step())

    def test_no_write_lock_during_io_and_status_recheck_before_retry(self):
        def post(*args, **kwargs):
            with store.transaction() as c:
                c.execute("UPDATE portal_meta SET status='done'")
            return 503, b""
        self.rpc("subscribe", params())
        self.add()
        with patch.object(events, "signed_post", side_effect=post):
            self.assertTrue(events.step())
        self.clock.return_value += 30
        self.assertFalse(events.step())

    def test_cancellation_during_tls_prevents_sending_any_payload(self):
        sid = self.rpc("subscribe", params())["result"]["id"]
        self.add()
        pending = response()
        self.socket.side_effect = [pending]

        def cancel(sock, **kwargs):
            self.assertEqual(self.rpc("unsubscribe", {"id": sid}), {"result": {}})
            return sock

        self.tls.side_effect = cancel
        self.assertTrue(events.step())
        pending.sendall.assert_not_called()
        self.assertEqual(self.rpc("status")["result"]["active"], 0)

    def test_id_alias_enforces_owner_and_idempotence(self):
        sid = self.rpc("subscribe", params())["result"]["id"]
        self.assertIn("error", self.rpc("unsubscribe", {"id": sid, "subscriptionId": "mismatch"}))
        with store.transaction() as c:
            c.execute("UPDATE portal_event_subs SET owner='other'")
        self.rpc("unsubscribe", {"subscriptionId": sid})
        with store.transaction() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM portal_event_subs").fetchone()[0], 1)
            c.execute("UPDATE portal_event_subs SET owner=?", (events.principal(events.verifier()),))
        for _ in range(2):
            self.assertEqual(self.rpc("unsubscribe", {"subscriptionId": sid}), {"result": {}})
        self.assertEqual(self.rpc("status")["result"]["active"], 0)


if __name__ == "__main__":
    unittest.main()
