"""Offline start-page API tests, using a disposable SQLite database."""

import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import io
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from flask import Flask, g, request
from PIL import Image

import startpage as page
import store as db


START = "/portal-api/v1/start"
WP = START + "/wallpaper/"


def data_uri(raw):
    return page.WALL_PREFIX + base64.b64encode(raw).decode("ascii")


def webp(color="red", size=(45, 26), *, animated=False):
    out = io.BytesIO()
    image = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90° clockwise before stripping metadata.
    exif[315] = "private photographer"
    image.save(out, "WEBP", lossless=True, exif=exif, xmp=b"private camera",
               icc_profile=b"private profile", save_all=animated,
               append_images=[Image.new("RGB", size, "green")] if animated else [])
    return data_uri(out.getvalue())


class StartPage(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(temp) / "start.db3"
        self.enterContext(patch.object(db, "DB", str(path)))
        with sqlite3.connect(path) as c:
            c.executescript("""
                CREATE TABLE on_categorys(id INTEGER PRIMARY KEY,name TEXT,weight INTEGER);
                INSERT INTO on_categorys VALUES(1,'待整理',1),(2,'我的工具',9);
                CREATE TABLE on_links(id INTEGER PRIMARY KEY,url TEXT,title TEXT,description TEXT,fid INTEGER);
                INSERT INTO on_links VALUES(1,'https://example.org/app','工具',NULL,2),
                                          (2,'https://example.org/article','文章','原描述',1);
            """)
        c.close()
        db.init()
        page.init()
        app = Flask(__name__)
        app.testing = True
        app.config["MAX_CONTENT_LENGTH"] = 3 * 1024 * 1024
        app.register_blueprint(page.bp)

        @app.before_request
        def parse():
            if request.method == "PATCH":
                g.data = request.get_json()

        @app.errorhandler(db.Invalid)
        def error(exc):
            return {"error": exc.message}, exc.code

        self.app = app
        self.client = app.test_client()

    def settings(self):
        return self.client.get(START).get_json()["settings"]

    def save(self, version, **values):
        r = self.client.patch(START, json={"version": version, **values})
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()["settings"]

    def test_defaults_payload_and_etag(self):
        original = self.client.get(START)
        self.assertEqual(original.status_code, 200)
        body = original.get_json()
        self.assertEqual(body["settings"], {"version": 1, "pins": [1], "engine": "google",
                         "theme": "blush", "blur": 0, "shade": 18, "wallpaper_id": None})
        self.assertEqual(body["categories"], [{"id": 2, "name": "我的工具"}, {"id": 1, "name": "待整理"}])
        self.assertEqual(body["bookmarks"][-1], {"id": 1, "title": "工具", "url": "https://example.org/app",
                                                "category_id": 2, "description": "", "icon": None})
        etag = original.headers["ETag"]
        r = self.client.get(START, headers={"If-None-Match": etag})
        self.assertEqual((r.status_code, r.data), (304, b""))
        out = io.BytesIO()
        Image.new("RGBA", (16, 16), "red").save(out, "PNG")
        with db.transaction() as c:
            c.execute("UPDATE portal_meta SET icon=? WHERE id=1", (out.getvalue(),))
        current = self.client.get(START, headers={"If-None-Match": etag})
        self.assertEqual(current.status_code, 200)
        icon = current.get_json()["bookmarks"][-1]["icon"]
        self.assertTrue(icon.startswith("data:image/png;base64,"))
        self.assertEqual(base64.b64decode(icon.split(",")[1]), out.getvalue())
        etag = current.headers["ETag"]
        with db.transaction() as c:
            c.execute("UPDATE on_links SET title='改标题' WHERE id=2")
        changed = self.client.get(START, headers={"If-None-Match": etag})
        self.assertEqual(changed.status_code, 200)
        self.save(1, shade=48)
        self.assertEqual(self.client.get(START, headers={"If-None-Match": changed.headers["ETag"]}).status_code, 200)

    def test_patch_persistence_and_stale_version(self):
        saved = self.save(1, pins=[2, 1], engine="bing", blur=40, shade=0, theme="alpine")
        self.assertEqual(saved["version"], 2)
        page.init()
        self.assertEqual(self.settings(), saved)
        other = self.app.test_client()
        self.assertEqual(other.get(START).get_json()["settings"], saved)
        self.assertEqual(other.patch(START, json={"version": 1, "pins": [], "shade": 80}).status_code, 409)
        self.assertEqual(self.settings(), saved)
        updated = self.save(2, theme="ocean")
        self.assertEqual(updated, {**saved, "version": 3, "theme": "ocean"})

    def test_concurrent_saves_have_one_winner(self):
        ready = threading.Barrier(2)

        def submit(engine):
            client = self.app.test_client()
            ready.wait(timeout=4)
            return client.patch(START, json={"version": 1, "engine": engine}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(submit, ["bing", "baidu"]))
        self.assertEqual(sorted(statuses), [200, 409])
        self.assertEqual(self.settings()["version"], 2)

    def test_reject_invalid_fields_types_and_missing_pins_atomically(self):
        original = self.settings()
        for invalid in [
            {"version": True}, {"blur": 41}, {"blur": True}, {"shade": -1}, {"shade": 81},
            {"engine": "arbitrary"}, {"theme": "custom"}, {"theme": ["ink"]},
            {"pins": [1, 1]}, {"pins": [2, 9]}, {"pins": [True]}, {"pins": ["1"]},
            {"pins": None}, {"pins": list(range(1, 502))}, {"wallpaper_id": "direct"},
            {"wallpaper": "direct"}, {"seeded": 1}, {"wall": False},
        ]:
            with self.subTest(keys=list(invalid)):
                result = self.client.patch(START, json={"version": 1, "shade": 22, **invalid})
                self.assertEqual(result.status_code, 400)
        for body in ({"version": 1}, {"theme": "ink"}, []):
            self.assertEqual(self.client.patch(START, json=body).status_code, 400)
        self.assertEqual(self.settings(), original)

    def test_seed_once_rollback_and_user_override(self):
        with db.transaction() as c:
            self.assertTrue(page.seed_pins(c, [2, 1]))
            self.assertFalse(page.seed_pins(c, [1, 2]))
        self.assertEqual(self.settings()["pins"], [2, 1])
        self.save(2, shade=60, theme="dusk")
        with db.transaction() as c:
            self.assertFalse(page.undo_seed(c, [1, 2]))
            self.assertTrue(page.undo_seed(c, [2, 1]))
        self.assertEqual(self.settings()["pins"], [1])
        self.assertEqual(self.settings()["shade"], 60)
        with db.transaction() as c:
            self.assertTrue(page.seed_pins(c, [2, 1]))
        self.save(5, pins=[2, 1])
        with db.transaction() as c:
            self.assertFalse(page.undo_seed(c, [2, 1]))
            self.assertFalse(page.seed_pins(c, [1]))

    def test_deliberately_empty_pins_survive_import(self):
        self.save(1, pins=[])
        with db.transaction() as c:
            self.assertFalse(page.seed_pins(c, [2, 1]))
        self.assertEqual(self.settings()["pins"], [])

    def test_failed_import_rolls_back_settings(self):
        with self.assertRaises(db.Invalid), db.transaction() as c:
            page.seed_pins(c, [1, 2])
            raise db.Invalid("import cancelled")
        self.assertEqual(self.settings()["version"], 1)
        with db.transaction() as c:
            self.assertTrue(page.seed_pins(c, [2]))

    def test_wallpaper_reencoded_retained_replaced_and_removed(self):
        original = webp()
        saved = self.save(1, wall=original)
        self.assertEqual(saved["theme"], "custom")
        url = WP + saved["wallpaper_id"]
        response = self.client.get(url)
        self.assertEqual((response.status_code, response.mimetype), (200, "image/webp"))
        self.assertEqual(sha256(response.data).hexdigest(), saved["wallpaper_id"])
        self.assertNotEqual(data_uri(response.data), original)
        self.assertNotIn(b"private", response.data)
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.size, (26, 45))
            self.assertFalse({"exif", "xmp", "icc_profile"} & image.info.keys())
        self.assertEqual(self.client.get(url, headers={"If-None-Match": response.headers["ETag"]}).status_code, 304)
        preset = self.save(2, theme="ink")
        self.assertEqual(preset["wallpaper_id"], saved["wallpaper_id"])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.save(3, theme="custom")
        replacement = self.save(4, wall=webp("blue"), theme="custom")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(START, json={"version": 4, "wall": None}).status_code, 409)
        new_url = WP + replacement["wallpaper_id"]
        self.assertEqual(self.client.get(new_url).status_code, 200)
        removed = self.save(5, wall=None)
        self.assertIsNone(removed["wallpaper_id"])
        self.assertEqual(removed["theme"], "blush")
        self.assertEqual(self.client.get(new_url).status_code, 404)
        self.assertEqual(self.client.get(WP + "invalid").status_code, 404)

    def test_reject_bad_oversized_and_animated_images(self):
        current = self.save(1, wall=webp())
        for invalid in (page.WALL_PREFIX + "not-base64", data_uri(b"<svg/>"), "data:image/png;base64,abc",
                        webp(size=(4097, 1)), webp(animated=True), data_uri(b"<html>VP8L</html>")):
            self.assertEqual(self.client.patch(START, json={"version": 2, "wall": invalid}).status_code, 400)
        large = data_uri(bytes(page.MAX_BYTES + 1))
        self.assertEqual(self.client.patch(START, json={"version": 2, "wall": large}).status_code, 413)
        self.assertEqual(self.settings(), current)


if __name__ == "__main__":
    unittest.main()
