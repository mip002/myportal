"""Owner-only MCP Events webhook adapter. Run one Gunicorn worker without preload."""

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit
import uuid

from flask import Flask, request
from werkzeug.exceptions import HTTPException

import metadata
from store import transaction


app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024
VERIFIER = Path("/run/dot-admin.sha256")
NAME = "bookmark.created"
DAY = 86_400_000
VERIFY_CACHE = 3_600_000
ROTATION = 300_000
BACKOFF = (5, 15, 45, 135)  # Seconds before attempts 2 through 5.
_changes = threading.Lock()
_thread = None


def now_ms():
    return int(time.time() * 1000)


def timestamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def init():
    # This service owns only these two tables. No trigger or write on user data.
    with transaction() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS portal_event_subs (
            sid TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, arguments TEXT NOT NULL,
            callback TEXT NOT NULL, signing_key BLOB NOT NULL, prior_key BLOB, prior_until INTEGER,
            verified INTEGER NOT NULL, expires INTEGER NOT NULL, after_id INTEGER NOT NULL)""")
        # A NULL next_ms is a terminal receipt. Keep it across refreshes and restarts.
        c.execute("""CREATE TABLE IF NOT EXISTS portal_event_receipts (
            sid TEXT NOT NULL, bookmark_id INTEGER NOT NULL, event_id TEXT UNIQUE NOT NULL,
            occurred INTEGER NOT NULL, attempts INTEGER NOT NULL, next_ms INTEGER,
            PRIMARY KEY(sid,bookmark_id))""")


class Fault(Exception):
    def __init__(self, code=-32602, message="Invalid params", reason=None):
        self.error = dict(code=code, message=message, data={"reason": reason} if reason else {})


def verifier():
    try:
        value = VERIFIER.read_text(encoding="ascii").removesuffix("\n").lower()
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch("[0-9a-f]{64}", value) else None


def principal(value):
    # Rotation of the only admin token also revokes subscriptions for its old identity.
    return hashlib.sha256(b"portal-events-v1:" + value.encode()).hexdigest() if value else None


def endpoint(url):
    if not isinstance(url, str) or len(url) > 8192 or not url.isascii() or re.search(r"[\x00-\x20\x7f\\#]", url):
        raise Fault()
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        if (u.scheme != "https" or u.netloc.lower() not in {host, host + ":443"} or len(host) > 253
                or not re.fullmatch(r"(?:(?!-)[a-z0-9-]{1,63}(?<!-)\.)*(?:openai|chatgpt)\.com", host)):
            raise Fault()
    except ValueError:
        raise Fault() from None
    return host, (u.path or "/") + ("?" + u.query if u.query else "")


def decode_key(secret):
    if not isinstance(secret, str) or not secret.startswith("whsec_"):
        raise Fault()
    try:
        key = base64.b64decode(secret[6:], validate=True)
    except (ValueError, binascii.Error):
        raise Fault() from None
    if not 24 <= len(key) <= 64:
        raise Fault()
    return key


def signed_post(url, sid, keys, message_id, payload, verification=False, ready=None):
    """Standard Webhooks signing over the exact bytes sent. Never redirect or use a proxy."""
    host, path = endpoint(url)
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    stamp = str(int(time.time()))
    signed = f"{message_id}.{stamp}.".encode() + body
    signatures = ["v1," + base64.b64encode(hmac.digest(key, signed, "sha256")).decode() for key in keys]
    headers = {"Host": host, "Content-Type": "application/json", "Connection": "close",
               "webhook-id": message_id, "webhook-timestamp": stamp,
               "webhook-signature": " ".join(signatures), "X-MCP-Subscription-Id": sid}
    deadline = time.monotonic() + 10
    conn = http.client.HTTPConnection(host, 443)
    conn.auto_open = False
    try:
        conn.sock = metadata._connect(host, 443, True, deadline)
        # A subscription or pending bookmark can change during DNS/TLS setup.
        # No application bytes have been sent at this point.
        if ready is not None and not ready():
            return 425, b""
        conn.sock.settimeout(metadata._remaining(deadline))
        conn.request("POST", path, body=body, headers=headers)
        with conn.getresponse() as response:
            metadata._remaining(deadline)
            if not verification or not 200 <= response.status < 300:
                return response.status, b""
            answer = bytearray()
            while len(answer) <= 4096:
                chunk = response.read1(4097 - len(answer))
                metadata._remaining(deadline)
                if not chunk:
                    break
                answer.extend(chunk)
            return response.status, bytes(answer) if len(answer) <= 4096 else b""
    finally:
        conn.close()


def verify(url, sid, key):
    challenge = secrets.token_urlsafe(32)
    deadline = time.monotonic() + 10
    reason = "challenge_failed"
    try:
        status, body = signed_post(url, sid, [key], "msg_verification_" + uuid.uuid4().hex,
                                   {"type": "verification", "challenge": challenge}, verification=True)
        if 200 <= status < 300:
            response = json.loads(body)
            echo = response.get("challenge") if isinstance(response, dict) else None
            if (time.monotonic() < deadline and isinstance(echo, str)
                    and hmac.compare_digest(echo.encode(), challenge.encode())):
                return
        elif 400 <= status < 600:
            reason = f"http_{status // 100}xx"
    except TimeoutError:
        reason = "timeout"
    except ssl.SSLError:
        reason = "tls_error"
    except (OSError, http.client.HTTPException):
        reason = "connection_refused"
    except (ValueError, RecursionError):
        pass
    raise Fault(-32015, "CallbackEndpointError", reason)


def remove(c, sid):
    c.execute("DELETE FROM portal_event_receipts WHERE sid=?", (sid,))
    c.execute("DELETE FROM portal_event_subs WHERE sid=?", (sid,))


def subscription(owner, params, unsubscribe):
    # ChatGPT normally cancels by the original name, arguments and webhook.
    # Also accept an ID-only cancellation from the authenticated owner.
    if unsubscribe and ("id" in params or "subscriptionId" in params):
        sid = params.get("id", params.get("subscriptionId"))
        if (not isinstance(sid, str) or not re.fullmatch(r"sub_[a-f0-9]{64}", sid)
                or params.get("subscriptionId", sid) != sid
                or params.keys() - {"id", "subscriptionId", "_meta"}):
            raise Fault()
        with _changes, transaction() as c:
            if c.execute("SELECT 1 FROM portal_event_subs WHERE sid=? AND owner=?", (sid, owner)).fetchone():
                remove(c, sid)
        return {}
    d = params.get("delivery")
    if (params.get("name") != NAME or params.get("arguments", {}) != {}
            or params.get("cursor") is not None or not isinstance(d, dict) or d.get("mode") != "webhook"):
        raise Fault()
    url = d.get("url")
    endpoint(url)
    identity = json.dumps([owner, url, NAME, {}], sort_keys=True, separators=(",", ":"))
    sid = "sub_" + hashlib.sha256(identity.encode()).hexdigest()
    # Serialize refreshes and cancellation in the single process. No network
    # request runs inside a database transaction.
    with _changes:
        if unsubscribe:
            with transaction() as c:
                remove(c, sid)
            return {}
        key = decode_key(d.get("secret"))
        ttl = params.get("ttlMs")
        if ttl is not None and (type(ttl) is not int or ttl <= 0):
            raise Fault()
        with transaction(False) as c:
            old = c.execute("SELECT * FROM portal_event_subs WHERE sid=?", (sid,)).fetchone()
        now = now_ms()
        if old and old["expires"] > now and old["verified"] + VERIFY_CACHE > now:
            verified = old["verified"]
        else:
            verify(url, sid, key)
            verified = now_ms()
        if principal(verifier()) != owner:
            raise Fault(-32024, "Forbidden")
        now = now_ms()
        expires = now + min(DAY, ttl or DAY)
        with transaction() as c:
            if old and old["expires"] > now:
                prior, until = old["prior_key"], old["prior_until"]
                if not hmac.compare_digest(old["signing_key"], key):
                    prior, until = old["signing_key"], now + ROTATION
                c.execute("""UPDATE portal_event_subs SET signing_key=?,prior_key=?,prior_until=?,
                             verified=?,expires=? WHERE sid=?""", (key, prior, until, verified, expires, sid))
            else:
                # No replay. Snapshot only the ID boundary, never prior bookmarks.
                remove(c, sid)
                floor = c.execute("SELECT coalesce(max(id),0) FROM on_links").fetchone()[0]
                c.execute("""INSERT INTO portal_event_subs
                             (sid,owner,name,arguments,callback,signing_key,verified,expires,after_id)
                             VALUES(?,?,?,'{}',?,?,?,?,?)""", (sid, owner, NAME, url, key, verified, expires, floor))
        return dict(id=sid, refreshBefore=timestamp(expires), cursor=None, truncated=False)


@app.errorhandler(HTTPException)
def http_error(exc):
    return {"error": Fault(-32600, "Invalid request").error}, exc.code


@app.errorhandler(Exception)
def internal_error(exc):
    # Never return or log request bodies, credentials, callback URLs, or network exceptions.
    return {"error": Fault(-32603, "Internal error").error}, 500


@app.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/health")
def health():
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return "forbidden", 403
    if not app.testing and (_thread is None or not _thread.is_alive()):
        return "unavailable", 503
    with transaction(False) as c:
        c.execute("SELECT id FROM portal_meta LIMIT 0")
        c.execute("SELECT sid FROM portal_event_subs LIMIT 0")
    return "ok"


@app.post("/portal-api/v1/events")
def rpc():
    expected = verifier()
    auth = request.headers.get("Authorization", "")
    if (not expected or not auth.startswith("Bearer ") or not auth[7:]
            or not hmac.compare_digest(hashlib.sha256(auth[7:].encode()).hexdigest(), expected)):
        return {"error": Fault(-32024, "Forbidden").error}, 401
    owner = principal(expected)
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("params"), dict):
            raise Fault()
        method, params = body.get("method"), body["params"]
        if method == "events/status":
            if params:
                raise Fault()
            with transaction(False) as c:
                count = c.execute("SELECT count(*) FROM portal_event_subs WHERE owner=? AND expires>?",
                                  (owner, now_ms())).fetchone()[0]
            return {"result": {"active": count}}
        if method not in ("events/subscribe", "events/unsubscribe"):
            raise Fault(-32601, "Method not found")
        return {"result": subscription(owner, params, method == "events/unsubscribe")}
    except Fault as exc:
        return {"error": exc.error}


def claim(owner):
    """Reserve a single due attempt durably before any network I/O."""
    now = now_ms()
    with transaction() as c:
        for stale in c.execute("SELECT sid FROM portal_event_subs WHERE expires<=? OR owner<>?",
                               (now, owner)).fetchall():
            remove(c, stale[0])
        c.execute("UPDATE portal_event_subs SET prior_key=NULL,prior_until=NULL WHERE prior_until<=?", (now,))
        row = c.execute("""SELECT s.*,m.id bookmark_id,l.add_time,r.event_id,r.occurred,r.attempts
                    FROM portal_event_subs s
                    CROSS JOIN portal_meta m ON m.id>s.after_id
                    JOIN on_links l ON l.id=m.id
                    LEFT JOIN portal_event_receipts r ON r.sid=s.sid AND r.bookmark_id=m.id
                    WHERE s.owner=? AND s.expires>? AND m.status='pending'
                      AND m.fetch_status IN ('ok','failed')
                      AND (r.event_id IS NULL OR r.next_ms<=?)
                    ORDER BY coalesce(r.next_ms,0),m.id LIMIT 1""", (owner, now, now)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["event_id"] = row["event_id"] or "evt_" + uuid.uuid4().hex
        item["occurred"] = row["occurred"] or int(row["add_time"]) * 1000
        item["attempts"] = (row["attempts"] or 0) + 1
        lease = now + 30_000 if item["attempts"] <= len(BACKOFF) else None
        c.execute("""INSERT INTO portal_event_receipts VALUES(?,?,?,?,?,?)
                     ON CONFLICT(sid,bookmark_id) DO UPDATE SET
                     attempts=excluded.attempts,next_ms=excluded.next_ms""",
                  (item["sid"], item["bookmark_id"], item["event_id"],
                   item["occurred"], item["attempts"], lease))
        return item


def ready_to_send(item):
    if principal(verifier()) != item["owner"]:
        return False
    with transaction(False) as c:
        return c.execute("""SELECT 1 FROM portal_event_subs s
            JOIN portal_event_receipts r ON r.sid=s.sid
            JOIN portal_meta m ON m.id=r.bookmark_id
            JOIN on_links l ON l.id=m.id
            WHERE r.event_id=? AND r.attempts=? AND s.owner=? AND s.expires>?
              AND s.signing_key=? AND m.status='pending' AND m.fetch_status IN ('ok','failed')""",
            (item["event_id"], item["attempts"], item["owner"], now_ms(), item["signing_key"])).fetchone() is not None


def step():
    owner = principal(verifier())
    if owner is None:
        return False
    with _changes:
        item = claim(owner)
    if not item or item["expires"] <= now_ms() or owner != principal(verifier()):
        return False
    keys = [item["signing_key"]]
    if item["prior_key"] and item["prior_until"] > now_ms():
        keys.append(item["prior_key"])
    payload = {"eventId": item["event_id"], "name": NAME, "timestamp": timestamp(item["occurred"]),
               "data": {"bookmark_id": item["bookmark_id"]}, "cursor": None}
    try:
        status, _ = signed_post(item["callback"], item["sid"], keys, item["event_id"], payload,
                                ready=lambda: ready_to_send(item))
        retry = status in (408, 425, 429) or 500 <= status < 600
    except (OSError, http.client.HTTPException, ValueError):
        retry = True
    except Fault:
        retry = False
    attempt = item["attempts"]
    next_ms = now_ms() + BACKOFF[attempt-1] * 1000 if retry and attempt <= len(BACKOFF) else None
    with transaction() as c:
        c.execute("UPDATE portal_event_receipts SET next_ms=? WHERE event_id=? AND attempts=?",
                  (next_ms, item["event_id"], attempt))
    return True


def worker():
    while True:
        try:
            if not step():
                time.sleep(3)
        except Exception:
            app.logger.warning("Event dispatcher temporarily unavailable")
            time.sleep(5)


if os.getenv("PORTAL_EVENTS_WORKER") == "1":
    init()
    _thread = threading.Thread(target=worker, name="portal-events", daemon=True)
    _thread.start()
