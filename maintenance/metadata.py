"""Public-page metadata for the bookmark worker. No cookies, proxies or URL logging."""

import http.client
import io
import ipaddress
import re
import socket
import ssl
import threading
import time
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from PIL import Image


_HTML_LIMIT = 384 * 1024
_ICON_LIMIT = 1024 * 1024
_WORKERS = threading.BoundedSemaphore(6)
_TLS = ssl.create_default_context()
_V6_UNICAST = ipaddress.ip_network("2000::/3")
_SPECIAL_V6 = [ipaddress.ip_network(net) for net in ("2001::/23", "2002::/16")]
_RETRYABLE = (OSError, http.client.HTTPException)


def _public(address):
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    if ip.version == 4:
        # The cloud infrastructure virtual address is not classified as private.
        return address != "168.63.129.16"
    return ip in _V6_UNICAST and not any(ip in net for net in _SPECIAL_V6)


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return min(4, seconds)


def _connect(host, port, secure, deadline):
    # Validate ALL answers once. Use the checked numeric sockaddr directly,
    # while retaining the actual hostname for TLS certificate verification.
    _remaining(deadline)
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not answers or not all(_public(info[4][0]) for info in answers):
        raise ValueError("non-public destination")
    for family, _, _, _, address in answers[:4]:
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
            if secure:
                sock.settimeout(_remaining(deadline))
                sock = _TLS.wrap_socket(sock, server_hostname=host)
            return sock
        except OSError:
            sock.close()
    raise OSError("unreachable")


def _request(url, icon, deadline):
    if len(url) > 8192 or re.search(r"[\x00-\x20\x7f\\]", url):
        raise ValueError("invalid URL")
    parts = urlsplit(url)
    port = {"http": 80, "https": 443}.get(parts.scheme)
    if not port or parts.port not in (None, port) or parts.username is not None:
        raise ValueError("invalid origin")
    host = (parts.hostname or "").encode("idna").decode("ascii")
    if ":" in host:
        host = str(ipaddress.IPv6Address(host))
        if "%" in host:
            raise ValueError("scope not permitted")
        authority = f"[{host}]"
    else:
        if len(host) > 253 or "." not in host or not re.fullmatch(r"[a-zA-Z0-9.-]+", host):
            raise ValueError("invalid host")
        authority = host
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parts.query:
        path += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~[]")
    conn = http.client.HTTPConnection(host, port)
    conn.auto_open = False
    try:
        conn.sock = _connect(host, port, parts.scheme == "https", deadline)
        conn.sock.settimeout(_remaining(deadline))
        conn.request("GET", path, headers={
            "Host": authority, "Connection": "close", "User-Agent": "MyPortal/1.0",
            "Accept-Encoding": "identity", "Accept": "image/*" if icon else "text/html,application/xhtml+xml",
        })
        with conn.getresponse() as response:
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                return urljoin(url, response.getheader("Location")), None, None
            if response.status >= 500 or response.status in (408, 425, 429):
                raise OSError("temporary response")
            if not 200 <= response.status < 300:
                return None, b"", ""
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                return None, b"", ""
            mime = response.headers.get_content_type()
            if not icon and "Content-Type" in response.headers and mime not in ("text/html", "application/xhtml+xml"):
                return None, b"", ""
            limit = _ICON_LIMIT + 1 if icon else _HTML_LIMIT
            data = bytearray()
            while len(data) < limit:
                _remaining(deadline)
                chunk = response.read1(min(32768, limit - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if not icon and b"</head>" in data[-len(chunk)-7:].lower():
                    break
            if icon and len(data) > _ICON_LIMIT:
                return None, b"", ""
            return None, bytes(data), response.headers.get_content_charset() or ""
    finally:
        conn.close()


def _fetch(url, icon, deadline):
    for _ in range(5):
        redirect, data, charset = _request(url, icon, deadline)
        if redirect is None:
            return url, data, charset
        url = redirect  # The next request repeats origin checks and DNS pinning.
    raise ValueError("too many redirects")


def _decode(data, charset):
    if not charset:
        found = re.search(rb"""charset\s*=\s*['"]?([\w-]+)""", data[:4096], re.I)
        charset = found.group(1).decode("ascii") if found else ""
    codec = {
        "gb2312": "gb18030", "gbk": "gb18030", "gb18030": "gb18030",
        "big5": "big5", "shift_jis": "shift_jis", "windows-1252": "cp1252",
        "iso-8859-1": "cp1252",
    }.get(charset.lower(), "utf-8-sig")
    return data.decode(codec, errors="replace")


def _clean(value, limit):
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", value).split())[:limit]


class _Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.in_title = False
        self.base = ""
        self.icons = []
        self.meta = {}

    def handle_starttag(self, tag, attrs):
        a = {k: v.strip() for k, v in attrs if v}
        if tag == "title":
            self.in_title = not self.title
        elif tag == "meta" and a.get("content"):
            key = (a.get("name") or a.get("property", "")).lower()
            if key in ("og:title", "description", "og:description", "og:logo", "logo"):
                self.meta.setdefault(key, a["content"])
        elif tag == "base" and not self.base:
            self.base = a.get("href", "")
        elif tag == "link" and a.get("href") and len(self.icons) < 32:
            rel = set(a.get("rel", "").lower().split())
            if rel & {"icon", "apple-touch-icon", "apple-touch-icon-precomposed", "logo"}:
                href = a["href"]
                if a.get("type") != "image/svg+xml" and not href.lower().split("?")[0].endswith(".svg"):
                    self.icons.append(href)

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False


def _png(data):
    # Do not serve bytes from the origin. Discard metadata and animation,
    # reject vector/active content, and re-encode the first frame as PNG.
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "ICO", "JPEG", "GIF", "WEBP")) as image:
            if max(image.size) > 1536:
                return None
            rgba = image.convert("RGBA")
            rgba.thumbnail((96, 96), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            Image.frombytes("RGBA", rgba.size, rgba.tobytes()).save(out, "PNG")
            return out.getvalue()
    except Exception:  # Malformed input can raise format-specific decoder errors.
        return None


def _collect(url, deadline, result):
    head = _Head()
    try:
        url, data, charset = _fetch(url, False, deadline)
        head.feed(_decode(data, charset))
        head.close()
        result["title"] = _clean("".join(head.title) or head.meta.get("og:title", ""), 240)
        result["description"] = _clean(head.meta.get("description") or head.meta.get("og:description", ""), 600)
    except _RETRYABLE:
        result["retry"] = True
    except ValueError:
        return

    fallback = urljoin(url, "/favicon.ico")
    candidates = {}
    for href in head.icons + [head.meta.get("og:logo"), head.meta.get("logo")]:
        if not href or len(href) > 8192:
            continue
        try:
            candidate = urljoin(urljoin(url, head.base), href)
            if urlsplit(candidate).scheme in ("http", "https"):
                candidates[candidate] = None
        except ValueError:
            continue
        if len(candidates) >= 3:
            break
    candidates[fallback] = None
    temporary = False
    for candidate in candidates:
        try:
            _, raw, _ = _fetch(candidate, True, deadline)
            if icon := _png(raw):
                result["icon"] = icon
                return
        except _RETRYABLE:
            temporary = True
        except ValueError:
            continue
    result["retry"] |= temporary


def collect(url: str, *, timeout: float = 15.0) -> dict:
    """Return title, description, icon (PNG bytes or None), and retry (bool).

    Metadata is untrusted plain text. Escape it when rendering or inserting
    into HTML. Only retry transient failures, with backoff in the caller.
    """
    result = {"title": "", "description": "", "icon": None, "retry": False}
    if timeout <= 0 or not _WORKERS.acquire(blocking=False):
        return {**result, "retry": True}
    deadline = time.monotonic() + timeout

    # Resolver calls and slowly trickling responses can outlive a socket
    # timeout. Bound caller latency as well as outstanding worker count.
    def work():
        try:
            _collect(url, deadline, result)
        except Exception:
            result["retry"] = True
        finally:
            _WORKERS.release()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return {**result, "retry": True} if thread.is_alive() else result
