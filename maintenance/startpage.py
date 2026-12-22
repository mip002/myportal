"""The owner's start page. app.py authenticates requests and parses g.data."""

import base64
import binascii
from functools import lru_cache
from hashlib import sha256
import io
import json
import re
import threading

from flask import Blueprint, Response, g, jsonify, request
from PIL import Image, ImageOps, WebPImagePlugin

import store as db
from store import Invalid, check


bp = Blueprint("startpage", __name__, url_prefix="/portal-api/v1/start")
ENGINES = ("google", "bing", "baidu")
THEMES = ("blush", "alpine", "ocean", "dusk", "ink", "custom")
MAX_PINS = 500
MAX_BYTES = 2 * 1024 * 1024
WALL_PREFIX = "data:image/webp;base64,"
_encoder = threading.Lock()


def init():
    with db.transaction() as c:
        # seeded: 0 = untouched defaults, 1 = import, 2 = explicit user choice.
        c.execute("""CREATE TABLE IF NOT EXISTS portal_start (
            id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL DEFAULT 1,
            pins TEXT NOT NULL DEFAULT '[1]', seeded INTEGER NOT NULL DEFAULT 0,
            engine TEXT NOT NULL DEFAULT 'google', theme TEXT NOT NULL DEFAULT 'blush',
            blur INTEGER NOT NULL DEFAULT 0, shade INTEGER NOT NULL DEFAULT 18,
            wallpaper_id TEXT, wallpaper BLOB)""")
        c.execute("INSERT OR IGNORE INTO portal_start(id) VALUES(1)")


def _settings(c):
    row = c.execute("""SELECT version,pins,engine,theme,blur,shade,wallpaper_id
                       FROM portal_start WHERE id=1""").fetchone()
    return {**dict(row), "pins": json.loads(row["pins"])}


def _pins(c, ids):
    check(isinstance(ids, list) and len(ids) <= MAX_PINS, f"最多固定 {MAX_PINS} 条收藏")
    for ident in ids:
        db.positive(ident)
    check(len(set(ids)) == len(ids), "固定收藏不能重复")
    if ids:
        placeholders = ",".join("?" for _ in ids)
        count = c.execute(f"SELECT COUNT(*) FROM on_links WHERE id IN ({placeholders})", ids).fetchone()[0]
        check(count == len(ids), "固定的收藏不存在")
    return json.dumps(ids, separators=(",", ":"))


def seed_pins(c, ids):
    """Called inside the importer's write transaction. Never replace a user's pins."""
    if c.execute("SELECT seeded FROM portal_start WHERE id=1").fetchone()[0]:
        return False
    c.execute("UPDATE portal_start SET pins=?, seeded=1, version=version+1 WHERE id=1", (_pins(c, ids),))
    return True


def undo_seed(c, ids):
    """Undo exactly one matching import before removing its links, preserving other settings."""
    row = c.execute("SELECT pins,seeded FROM portal_start WHERE id=1").fetchone()
    if row["seeded"] != 1 or json.loads(row["pins"]) != ids:
        return False
    c.execute("UPDATE portal_start SET pins='[1]', seeded=0, version=version+1 WHERE id=1")
    return True


def _decode(raw, size):
    # Free the decoder's canvas before the encoder allocates its own buffers.
    with Image.open(io.BytesIO(raw), formats=("WEBP",)) as image:
        check(image.size == size and not image.is_animated, "请上传静态 WebP 图片")
        image.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
        return ImageOps.exif_transpose(image)


def _webp(value):
    check(isinstance(value, str) and value.startswith(WALL_PREFIX), "请上传 WebP 图片")
    check(len(value) - len(WALL_PREFIX) <= ((MAX_BYTES + 2) // 3) * 4, "壁纸不能超过 2 MiB", 413)
    try:
        raw = base64.b64decode(value[len(WALL_PREFIX):], validate=True)
    except (ValueError, binascii.Error):
        raise Invalid("壁纸数据格式有误") from None
    check(len(raw) <= MAX_BYTES, "壁纸不能超过 2 MiB", 413)
    # Pillow 13 allocates a WebP canvas during open(). Check the header first
    # using the same parser as the pinned decoder, before allocating that canvas.
    size = WebPImagePlugin._get_size(raw[:30])
    check(size and min(size) > 0, "无法读取 WebP 壁纸")
    check(max(size) <= 4096 and size[0] * size[1] <= 4096 * 2160,
          "壁纸长边不能超过 4096 像素，总像素不能超过 4096 × 2160")
    check(_encoder.acquire(blocking=False), "另一张壁纸正在处理，请稍后重试", 429)
    try:
        with _decode(raw, size) as image:
            image.info.clear()
            out = io.BytesIO()
            image.save(out, "WEBP", quality=85, method=4, exif=b"", xmp=b"", icc_profile=b"")
            return out.getvalue()
    except Invalid:
        raise
    except (ValueError, OSError, SyntaxError, RuntimeError, TypeError, Image.DecompressionBombError):
        raise Invalid("无法读取 WebP 壁纸") from None
    finally:
        _encoder.release()


def _icon(raw):
    if not isinstance(raw, bytes) or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


@lru_cache(maxsize=128)
def _thumb(raw):
    if not raw:
        return None
    with Image.open(io.BytesIO(raw), formats=("PNG",)) as img:
        img.thumbnail((32,32),Image.Resampling.LANCZOS)
        stream=io.BytesIO()
        img.save(stream,"WEBP",quality=78,method=2)
        return "data:image/webp;base64,"+base64.b64encode(stream.getvalue()).decode()


def snapshot(preview=False):
    with db.transaction(False) as c:
        settings = _settings(c)
        categories = db.category_names(c, "rail")
        profile_categories = db.category_names(c, "profile")
        bookmarks = []
        for row in c.execute("""
            SELECT l.id,l.url,l.title,coalesce(l.description,'') description,l.fid category_id,m.icon
            FROM on_links l LEFT JOIN portal_meta m ON m.id=l.id ORDER BY l.id DESC"""):
            item = dict(row)
            if preview:
                item["icon"] = _thumb(item["icon"]) if item["id"] in settings["pins"][:30] else None
            else:
                item["icon"] = _icon(item["icon"])
            bookmarks.append(item)
    return dict(bookmarks=bookmarks, categories=categories, profile_categories=profile_categories, settings=settings)


@bp.get("")
def start():
    response = jsonify(**snapshot(preview=request.args.get("preview")=="1"))
    # Icon writes don't necessarily change the corresponding bookmark version.
    response.set_etag(sha256(response.get_data()).hexdigest())
    return response.make_conditional(request)


@bp.patch("")
def update():
    data = g.data
    allowed = {"version", "pins", "engine", "theme", "blur", "shade", "wall"}
    check(isinstance(data, dict) and data.keys() <= allowed and len(data) > 1)
    expected = db.positive(data.get("version"))
    if "engine" in data:
        check(data["engine"] in ENGINES, "搜索引擎无效")
    if "theme" in data:
        check(data["theme"] in THEMES, "壁纸主题无效")
    for key, limit in (("blur", 40), ("shade", 80)):
        if key in data:
            check(type(data[key]) is int and 0 <= data[key] <= limit, "壁纸参数超出范围")

    # Keep image decoding outside the SQLite write lock. Check the version
    # in the transaction even if another device saved during conversion.
    wall = _webp(data["wall"]) if data.get("wall") is not None else None
    with db.transaction() as c:
        current = _settings(c)
        check(current["version"] == expected, "设置已在其他设备更改，请刷新后重试", 409)
        fields = {k: data[k] for k in ("engine", "theme", "blur", "shade") if k in data}
        if "pins" in data:
            fields.update(pins=_pins(c, data["pins"]), seeded=2)
        if "wall" in data:
            fields.update(wallpaper=wall, wallpaper_id=sha256(wall).hexdigest() if wall else None)
            if wall:
                fields.setdefault("theme", "custom")
            elif current["theme"] == "custom":
                fields.setdefault("theme", "blush")
        if fields.get("theme", current["theme"]) == "custom":
            check(fields.get("wallpaper_id", current["wallpaper_id"]), "请先上传自定义壁纸")
        assignments = ", ".join(f"{key}=?" for key in fields)
        c.execute(f"UPDATE portal_start SET {assignments}, version=version+1 WHERE id=1", tuple(fields.values()))
        return {"settings": _settings(c)}


@bp.get("/wallpaper/<digest>")
def wallpaper(digest):
    check(re.fullmatch(r"[a-f0-9]{64}", digest), "未找到壁纸", 404)
    with db.transaction(False) as c:
        row = c.execute("SELECT wallpaper FROM portal_start WHERE id=1 AND wallpaper_id=?", (digest,)).fetchone()
    check(row and row[0], "未找到壁纸", 404)
    response = Response(row[0], mimetype="image/webp")
    response.set_etag(digest)
    return response.make_conditional(request)
