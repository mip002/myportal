"""Offline authorization checks. No live accounts, credentials or network calls."""

import base64
from contextlib import nullcontext
from hashlib import sha256
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
PORTAL = "/portal-api/v1/"
ACCESS = "/access-api/v1/"
OWNER = {"Remote-User": "admin"}
WEB = {**OWNER, "Origin": "https://portal.example.invalid", "X-Portal": "1"}


def bearer(label):
    return {"Authorization": "Bearer offline-" + label}


def digest(label):
    return sha256(("offline-" + label).encode()).hexdigest()


ADMIN = bearer("admin")
DOT = bearer("dot")
EXT = bearer("extension")


def load_module(name, relative_path):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class AdminAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        synthetic = cls.folder / "fixtures.json"
        synthetic.write_text(json.dumps({name: digest(name) for name in ("extension", "dot")}))
        db = cls.folder / "bookmarks.db3"
        with sqlite3.connect(db) as connection:
            connection.executescript("""
                CREATE TABLE on_categorys(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
                    weight INTEGER NOT NULL DEFAULT 0, add_time TEXT NOT NULL DEFAULT '1',
                    property INTEGER NOT NULL DEFAULT 1, font_icon TEXT, fid INTEGER NOT NULL DEFAULT 0,
                    description TEXT DEFAULT '', up_time TEXT DEFAULT '');
                CREATE TABLE on_shares(id INTEGER PRIMARY KEY, cid INTEGER NOT NULL);
                CREATE TABLE on_links(id INTEGER PRIMARY KEY, url TEXT UNIQUE, fid INTEGER, title TEXT,
                    description TEXT, add_time TEXT, up_time TEXT, property INTEGER, font_icon TEXT,
                    url_standby TEXT, weight INTEGER DEFAULT 0);
                INSERT INTO on_categorys(id,name,weight) VALUES(1,'待整理',90),(2,'我的工具',100);
                INSERT INTO on_links(id,url,fid,title,add_time) VALUES(1,'https://example.org/app',2,'工具','1');
            """)
        connection.close()
        cls.enterClassContext(patch("socket.getaddrinfo", side_effect=AssertionError("offline test")))
        cls.enterClassContext(patch.dict(os.environ, {
            "PORTAL_HOST": "portal.example.invalid", "PORTAL_DB": str(db), "PORTAL_KEYS": str(synthetic), "IDENTITY_HOME": str(cls.folder),
        }))
        cls.enterClassContext(patch.dict(sys.modules))
        load_module("store", "maintenance/store.py")
        load_module("startpage", "maintenance/startpage.py")

        # Frontend build artifacts are optional for an offline API test.
        read = Path.read_text

        def read_fixture(path, *args, **kwargs):
            if path.parent == ROOT / "maintenance/start":
                return ""
            if path.name == "release.json":
                return json.dumps({"size":"0", "version":"offline", "sha256":"fixture",
                                   "origin": WEB["Origin"], "extension_id":"a" * 32})
            return read(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_fixture):
            cls.portal = load_module("test_portal_service", "maintenance/app.py")
        # Only provider file synchronization and locks depend on Linux / Authelia.
        # Exercise the real account ACL and mutation functions with in-memory identities.
        with patch.dict(sys.modules, {"fcntl": SimpleNamespace(), "yaml": SimpleNamespace()}):
            cls.acl = load_module("accounts", "access/accounts.py")
        sys.modules["accounts"] = cls.acl
        cls.friends = {}
        cls.acl.read = lambda: cls.friends
        cls.acl.edit = lambda: nullcontext(cls.friends)
        cls.acl.sync_provider = lambda users: None
        cls.acl.PasswordHasher = lambda: SimpleNamespace(hash=lambda _: "synthetic")
        cls.access = load_module("test_access_service", "access/app.py")
        cls.verifier = cls.folder / "admin.fixture"
        for service in (cls.portal, cls.access):
            service.DOT_ADMIN_FILE = cls.verifier
            service.app.testing = True

    def setUp(self):
        # A fresh copy keeps IDs, revisions and history independent of test order.
        db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "case.db3"
        shutil.copyfile(self.portal.db.DB, db)
        self.enterContext(patch.object(self.portal.db, "DB", str(db)))
        self.verifier.write_text(digest("admin") + "\n", encoding="ascii")
        self.friends.clear()
        self.p = self.portal.app.test_client()
        self.a = self.access.app.test_client()

    def test_missing_corrupt_verifier_and_rotation(self):
        for service in (self.portal, self.access):
            with patch.object(service, "DOT_ADMIN_FILE", self.folder / "absent"):
                path = PORTAL + "state" if service is self.portal else ACCESS + "users"
                client = service.app.test_client()
                self.assertEqual(client.get(path, headers=ADMIN).status_code, 401)
                self.assertEqual(client.get(path, headers=OWNER).status_code, 200)
        for bad in (b"", b"\xff", b"invalid", (digest("admin") + "\nsecond line").encode()):
            self.verifier.write_bytes(bad)
            self.assertEqual(self.a.get(ACCESS + "users", headers=ADMIN).status_code, 401)
            self.assertEqual(self.p.get(PORTAL + "state", headers=ADMIN).status_code, 401)
            self.assertEqual(self.p.get(PORTAL + "pending", headers=DOT).status_code, 200)
        self.verifier.write_bytes((digest("replacement").upper() + "\r\n").encode())
        for client, path in [(self.a, ACCESS + "me"), (self.p, PORTAL + "state")]:
            self.assertEqual(client.get(path, headers=ADMIN).status_code, 401)
            self.assertEqual(client.get(path, headers=bearer("replacement")).status_code, 200)

    def test_invalid_bearer_never_falls_back_to_sso(self):
        for client, path in ((self.a, ACCESS + "users"), (self.p, PORTAL + "state")):
            fake = {"X-Forwarded-User": "admin", "X-Auth-User": "admin", "X-Dot-Admin": "1"}
            self.assertIn(client.get(path, headers=fake).status_code, (401, 403))
            self.assertIn(client.get(path).status_code, (401, 403))
            for auth in ("", "Bearer ", "Basic bad", "Bearer bad", "Bearer offline-admin, Bearer bad"):
                r = client.get(path, headers={**WEB, "Authorization": auth})
                self.assertEqual(r.status_code, 401)

    def test_bearer_is_api_only(self):
        for client, paths in [
            (self.p, ("/", "/manage/", "/extension/", "/icons/1", "/health")),
            (self.a, ("/shared/", "/people/", "/check/example", "/health")),
        ]:
            for path in paths:
                self.assertEqual(client.get(path, headers=ADMIN).status_code, 403, path)
        self.assertEqual(self.a.post("/auth/api/firstfactor", headers=ADMIN, json={}).status_code, 403)
        self.assertEqual(self.p.get("/health").status_code, 200)

    def test_legacy_scopes_stay_separate(self):
        for headers in (DOT, EXT):
            for path in ("state", "start"):
                self.assertEqual(self.p.get(PORTAL + path, headers={**OWNER, **headers}).status_code, 403)
            for path in ("me", "users"):
                self.assertEqual(self.a.get(ACCESS + path, headers={**OWNER, **headers}).status_code, 401)
        self.assertEqual(self.p.get(PORTAL + "pending", headers=EXT).status_code, 403)
        self.assertEqual(self.p.get(PORTAL + "pending", headers=DOT).status_code, 200)
        item = {"url": "https://example.org/extension"}
        created = self.p.post(PORTAL + "bookmarks", headers=EXT, json=item).get_json()
        self.assertEqual(set(created["bookmark"]), {"id"})
        self.assertEqual(self.p.post(PORTAL + "bookmarks", headers=DOT, json=item).status_code, 403)

    def test_portal_writes_versions_locks_and_history(self):
        category = self.p.post(PORTAL + "categories", headers=ADMIN, json={"name": "课程"}).get_json()["category"]
        added = self.p.post(PORTAL + "bookmarks", headers=ADMIN,
                            json={"url": "https://example.org/notes", "title": "Notes"}).get_json()["bookmark"]
        ident = added["id"]
        path = PORTAL + f"bookmarks/{ident}"
        for view in ("state", "pending"):
            records = self.p.get(PORTAL + view, headers=ADMIN).get_json()["bookmarks"]
            self.assertIn(ident, [item["id"] for item in records])
        self.assertEqual(self.p.post(path + "/retry", headers=ADMIN, json={}).status_code, 200)
        change = {"version": added["version"], "title": "课程笔记"}
        edited = self.p.patch(path, headers=ADMIN, json=change).get_json()["bookmark"]
        self.assertEqual(edited["locks"], ["title"])
        self.assertEqual(self.p.patch(path, headers=ADMIN, json=change).status_code, 409)
        batch = {"changes": [{"id": ident, "version": edited["version"], "title": "auto"}]}
        self.assertEqual(self.p.post(PORTAL + "batch", headers=ADMIN, json=batch).status_code, 409)
        history = self.p.get(PORTAL + "history", headers=ADMIN).get_json()["history"]
        record = next(h for h in history if h["bookmark_id"] == ident)
        self.assertEqual(record["actor"], "user")
        self.assertNotIn(record, self.p.get(PORTAL + "history", headers=DOT).get_json()["history"])
        restore = PORTAL + f'history/{record["id"]}/restore'
        self.assertEqual(self.p.post(restore, headers=ADMIN, json={}).get_json()["restored"], 1)
        pending = self.p.get(PORTAL + "pending", headers=ADMIN).get_json()["bookmarks"]
        original = next(b for b in pending if b["id"] == ident)
        self.assertEqual(original["title"], "Notes")
        batch = {"changes": [{"id": ident, "version": original["version"], "category_id": category["id"]}]}
        batch_id = self.p.post(PORTAL + "batch", headers=ADMIN, json=batch).get_json()["batch_id"]
        undo = self.p.post(PORTAL + f"batches/{batch_id}/restore", headers=ADMIN, json={})
        self.assertEqual(undo.get_json()["restored"], 1)

    def seed_categories(self):
        names = ["工作", "文档", "资料", "影音", "书籍", "创作",
                 "教程", "办公", "阅读", "写作", "旅行"]
        with self.portal.db.transaction() as c:
            c.executemany("INSERT INTO on_categorys(id,name) VALUES(?,?)", enumerate(names, 3))
            c.execute("UPDATE on_categorys SET description='旧描述',font_icon='cloud',weight=20 WHERE id=4")
            for ident, (cid, title) in enumerate([(4, "示例文档"), (5, "参考资料"), (7, "示例书籍"),
                                                  (8, "草稿一"), (8, "草稿二"), (8, "草稿三")], 2):
                c.execute("INSERT INTO on_links(id,fid,title,url,add_time) VALUES(?,?,?,?,'1')",
                          (ident, cid, title, f"https://example.org/{ident}"))
                c.execute("""INSERT INTO portal_meta(id,original_title,status,locks)
                             VALUES(?,?,'done','["title"]')""", (ident, title))
            c.execute("""UPDATE portal_start SET pins='[2,1,6]' WHERE id=1""")
        return self.p.get(PORTAL + "categories", headers=ADMIN).get_json()

    def db_snapshot(self):
        with self.portal.db.transaction(False) as c:
            return list(c.iterdump())

    def category_request(self, initial, actions, *, preview=False, expected=200):
        path = PORTAL + ("categories/preview" if preview else "categories/manage")
        payload = {"revision": initial["revision"], "actions": actions}
        result = self.p.post(path, headers=ADMIN, json=payload)
        self.assertEqual(result.status_code, expected, result.get_json())
        return result.get_json()

    def test_category_preview_merge_split_and_restore(self):
        initial = self.seed_categories()
        self.assertEqual(len(initial["categories"]), 13)
        self.assertEqual(initial["bookmarks"], 7)
        self.assertEqual(initial["categories"][0]["locked_ids"], [1])
        actions = [
            {"action": "merge", "id": 4, "target_id": 3},
            {"action": "merge", "id": 5, "target_id": 3},
            {"action": "merge", "id": 7, "target_id": 6},
            {"action": "move", "id": 8, "target_id": 10, "bookmark_ids": [5, 7]},
            {"action": "move", "id": 8, "target_id": 9, "bookmark_ids": [6]},
            {"action": "delete", "id": 8},
        ]
        original = self.db_snapshot()
        start = self.p.get(PORTAL + "start", headers=ADMIN).get_json()
        preview = self.category_request(initial, actions, preview=True)
        self.assertTrue(preview["preview"])
        self.assertNotIn("batch_id", preview)
        self.assertEqual(self.db_snapshot(), original)
        result = self.category_request(initial, actions)
        self.assertFalse(result["preview"])
        for key in ("categories", "revision", "moved_ids", "removed_ids", "bookmarks"):
            self.assertEqual(result[key], preview[key])
        self.assertEqual(result["removed_ids"], [4, 5, 7, 8])
        self.assertEqual(result["moved_ids"], [2, 3, 4, 5, 6, 7])
        members = {c["id"]: c["bookmark_ids"] for c in result["categories"]}
        self.assertEqual(members, {1: [], 2: [1], 3: [2, 3], 6: [4], 9: [6], 10: [5, 7], 11: [], 12: [], 13: []})
        state = self.p.get(PORTAL + "state", headers=ADMIN).get_json()
        for item in state["bookmarks"]:
            if item["id"] != 1:
                self.assertEqual((item["version"], item["locks"], item["status"]), (2, ["title"], "done"))
        history = self.p.get(PORTAL + "history", headers=ADMIN).get_json()["history"]
        self.assertEqual([h["batch_id"] for h in history], [result["batch_id"]] * 6)
        single = PORTAL + f'history/{history[0]["id"]}/restore'
        self.assertEqual(self.p.post(single, headers=ADMIN, json={}).status_code, 409)
        restore = PORTAL + f'batches/{result["batch_id"]}/restore'
        self.assertEqual(self.p.post(restore, headers=DOT, json={}).status_code, 403)
        undo = self.p.post(restore, headers=ADMIN, json={}).get_json()
        self.assertEqual(undo["restored"], 6)
        restored = self.p.get(PORTAL + "categories", headers=ADMIN).get_json()
        self.assertEqual(restored["categories"], initial["categories"])
        self.assertEqual(restored["history"][0]["actions"], actions)
        self.assertEqual(restored["history"][0]["undone_by"], undo["batch_id"])
        self.assertEqual(self.p.get(PORTAL + "start", headers=ADMIN).get_json(), start)
        with self.portal.db.transaction(False) as c:
            row = c.execute("SELECT description,font_icon,property FROM on_categorys WHERE id=4").fetchone()
            self.assertEqual(tuple(row), ("旧描述", "cloud", 1))
        self.assertEqual(self.p.post(restore, headers=ADMIN, json={}).status_code, 409)

    def test_category_rename_order_profile_hidden_and_metadata_only_restore(self):
        initial = self.seed_categories()
        start = self.p.get(PORTAL + "start", headers=ADMIN).get_json()
        actions = [
            {"action": "edit", "id": 3, "name": "工作资料", "weight": 300},
            {"action": "edit", "id": 4, "location": "profile"},
            {"action": "edit", "id": 8, "location": "hidden"},
        ]
        result = self.category_request(initial, actions)
        self.assertEqual(result["moved_ids"], [])
        for path in ("start", "start?preview=1"):
            view = self.p.get(PORTAL + path, headers=ADMIN).get_json()
            self.assertEqual(view["categories"][0], {"id": 3, "name": "工作资料"})
            self.assertEqual(view["profile_categories"], [{"id": 4, "name": "文档"}])
            self.assertTrue({4, 8}.isdisjoint(c["id"] for c in view["categories"]))
            self.assertEqual(view["bookmarks"], start["bookmarks"])
            self.assertEqual(view["settings"]["pins"], [2, 1, 6])
        for path, expected in (("state", {4, 8}), ("pending", {4})):
            view = self.p.get(PORTAL + path, headers=ADMIN).get_json()
            self.assertEqual({4, 8} & {c["id"] for c in view["categories"]}, expected)
        restore = PORTAL + f'batches/{result["batch_id"]}/restore'
        self.assertEqual(self.p.post(restore, headers=ADMIN, json={}).status_code, 200)
        self.assertEqual(self.p.get(PORTAL + "start", headers=ADMIN).get_json(), start)

    def test_category_legacy_credentials_and_missing_csrf(self):
        initial = self.seed_categories()
        payload = {"revision": initial["revision"], "actions": [{"action": "delete", "id": 13}]}
        before = self.db_snapshot()
        for auth in (DOT, EXT):
            self.assertEqual(self.p.get(PORTAL + "categories", headers={**WEB, **auth}).status_code, 403)
        for path in ("categories/preview", "categories/manage"):
            for auth in ({**WEB, **DOT}, {**WEB, **EXT}, OWNER):
                self.assertEqual(self.p.post(PORTAL + path, headers=auth, json=payload).status_code, 403)
        self.assertEqual(self.db_snapshot(), before)

    def test_category_locks_inbox_references_and_atomic_failure(self):
        self.seed_categories()
        with self.portal.db.transaction() as c:
            c.execute("UPDATE on_categorys SET fid=11 WHERE id=13")
            c.execute("INSERT INTO on_shares(cid) VALUES(12)")
        initial = self.p.get(PORTAL + "categories", headers=ADMIN).get_json()
        before = self.db_snapshot()
        for invalid in [
            {"action": "edit", "id": 1, "name": "不可重命名"},
            {"action": "merge", "id": 1, "target_id": 9},
            {"action": "delete", "id": 1},
            {"action": "merge", "id": 2, "target_id": 9},
            {"action": "move", "id": 2, "target_id": 9, "bookmark_ids": [1]},
            {"action": "delete", "id": 11},
            {"action": "delete", "id": 12},
            {"action": "delete", "id": 8},
            {"action": "edit", "id": 8, "name": "教程"},
            {"action": "move", "id": 8, "target_id": 9, "bookmark_ids": [5, 5]},
        ]:
            with self.subTest(action=invalid):
                self.category_request(initial, [{"action": "merge", "id": 4, "target_id": 3}, invalid],
                                      expected=409)
                self.assertEqual(self.db_snapshot(), before)

    def test_category_restore_requires_existing_parent(self):
        self.seed_categories()
        with self.portal.db.transaction() as c:
            c.execute("UPDATE on_categorys SET fid=11 WHERE id=13")
        initial = self.p.get(PORTAL + "categories", headers=ADMIN).get_json()
        child = self.category_request(initial, [{"action": "delete", "id": 13}])
        parent = self.category_request(child, [{"action": "delete", "id": 11}])
        path = PORTAL + f'batches/{child["batch_id"]}/restore'
        before = self.db_snapshot()
        self.assertEqual(self.p.post(path, headers=ADMIN, json={}).status_code, 409)
        self.assertEqual(self.db_snapshot(), before)
        self.assertEqual(self.p.post(PORTAL + f'batches/{parent["batch_id"]}/restore',
                                     headers=ADMIN, json={}).status_code, 200)
        self.assertEqual(self.p.post(path, headers=ADMIN, json={}).status_code, 200)

    def test_category_restore_does_not_overwrite_reused_name(self):
        initial = self.seed_categories()
        result = self.category_request(initial, [
            {"action": "edit", "id": 4, "name": "域名", "location": "profile"},
            {"action": "merge", "id": 8, "target_id": 10},
        ])
        new = self.p.post(PORTAL + "categories", headers=ADMIN, json={"name": "创作"})
        self.assertNotEqual(new.get_json()["category"]["id"], 8)
        before = self.db_snapshot()
        path = PORTAL + f'batches/{result["batch_id"]}/restore'
        self.assertEqual(self.p.post(path, headers=ADMIN, json={}).status_code, 409)
        self.assertEqual(self.db_snapshot(), before)

    def test_category_stale_revision_and_failed_restore_are_atomic(self):
        initial = self.seed_categories()
        actions = [{"action": "merge", "id": 8, "target_id": 9}]
        self.category_request(initial, actions, preview=True)
        path = PORTAL + "bookmarks/5"
        edit = self.p.patch(path, json={"version": 1, "title": "修订"}, headers=ADMIN)
        self.assertEqual(edit.status_code, 200)
        before = self.db_snapshot()
        self.category_request(initial, actions, expected=409)
        self.assertEqual(self.db_snapshot(), before)
        latest = self.p.get(PORTAL + "categories", headers=ADMIN).get_json()
        result = self.category_request(latest, actions)
        edit = self.p.patch(path, json={"version": 3, "title": "后续编辑"}, headers=ADMIN)
        self.assertEqual(edit.status_code, 200)
        before_undo = self.db_snapshot()
        path = PORTAL + f'batches/{result["batch_id"]}/restore'
        self.assertEqual(self.p.post(path, headers=ADMIN, json={}).status_code, 409)
        self.assertEqual(self.db_snapshot(), before_undo)

    def test_start_settings_and_wallpaper(self):
        path = PORTAL + "start"
        version = self.p.get(path, headers=ADMIN).get_json()["settings"]["version"]
        image = io.BytesIO()
        Image.new("RGB", (8, 8), "blue").save(image, "WEBP")
        changes = {"version": version, "wall": "data:image/webp;base64," + base64.b64encode(image.getvalue()).decode()}
        saved = self.p.patch(path, headers=ADMIN, json=changes).get_json()["settings"]
        self.assertEqual(saved["theme"], "custom")
        wall = path + "/wallpaper/" + saved["wallpaper_id"]
        self.assertEqual(self.p.get(wall, headers=ADMIN).mimetype, "image/webp")
        self.assertEqual(self.p.patch(path, headers=ADMIN, json=changes).status_code, 409)

    def test_friends_and_reserved_owner(self):
        users = ACCESS + "users"
        me = self.a.get(ACCESS + "me", headers=ADMIN).get_json()
        self.assertTrue(me["owner"])
        self.assertEqual(me["username"], "admin")
        payload = {"username": "friend", "display_name": "Friend", "tools": []}
        created = self.a.post(users, headers=ADMIN, json=payload).get_json()
        self.assertIn("password", created)
        old = {"Remote-User": self.friends["friend"]["principal"]}
        friend = users + "/friend"
        grants = {"enabled": True, "tools": ["example"]}
        self.assertEqual(self.a.patch(friend, headers=ADMIN, json=grants).status_code, 200)
        limited = self.a.get(ACCESS + "me", headers=old).get_json()
        self.assertFalse(limited["owner"])
        self.assertEqual([t["id"] for t in limited["tools"]], ["example"])
        self.assertEqual(self.a.get(users, headers=old).status_code, 403)
        self.assertEqual(self.a.patch(friend, headers={**WEB, **old}, json=grants).status_code, 403)
        self.assertEqual(self.p.get(PORTAL + "state", headers=old).status_code, 401)
        self.assertEqual(self.a.patch(users + "/admin", headers=ADMIN, json=grants).status_code, 403)
        self.assertEqual(self.a.post(friend + "/reset", headers=ADMIN, json={}).status_code, 200)
        self.assertEqual(self.a.get(ACCESS + "me", headers=old).status_code, 403)
        listing = self.a.get(users, headers=ADMIN).get_json()["users"]
        self.assertEqual([u["username"] for u in listing], ["friend"])
        self.assertTrue({"digest", "password", "principal"}.isdisjoint(listing[0]))

    def test_home_deep_links_and_extension_editing(self):
        for url, destination in [("/nav/", "/"), ("/?asset=legacy", "/"), ("/manage/", "/?library=1"),
                                 ("/manage/?edit=1", "/?edit=1"), ("/manage/?add=1", "/?add=1"),
                                 ("/manage/?edit=//bad.invalid", "/?library=1")]:
            self.assertEqual(self.p.get(url, headers=OWNER).location, destination)
            self.assertEqual(self.p.get(url).status_code, 401)
        self.assertEqual(self.p.get("/manage/app.js", headers=OWNER).status_code, 404)
        ext = {**WEB, "Origin": self.portal.EXTENSION}
        path = PORTAL + "bookmarks/1"
        change = {"version": 1, "note": "来自新标签页"}
        for headers in [EXT, DOT, {**ext, "Origin":"chrome-extension://unknown"}]:
            self.assertEqual(self.p.patch(path, headers=headers,json=change).status_code, 403)
        for headers in (EXT, DOT):
            self.assertEqual(self.p.get(PORTAL + "editor/1", headers=headers).status_code, 403)
        self.assertIsNone(self.p.get(PORTAL + "editor", headers=OWNER).get_json()["bookmark"])
        self.assertEqual(self.p.get(PORTAL + "editor/1", headers=OWNER).get_json()["bookmark"]["id"],1)
        saved = self.p.patch(path, headers=ext, json=change)
        self.assertEqual(saved.get_json()["bookmark"]["note"], change["note"])
        self.assertEqual(self.p.post(PORTAL+"bookmarks", headers=EXT,
                         json={"url": "https://example.org/t", "category_id":2}).status_code, 403)

    def test_browser_csrf_still_applies(self):
        for client, path, body in [
            (self.a, ACCESS + "users", {"username": "qa-user", "display_name": "QA User", "tools": []}),
            (self.p, PORTAL + "categories", {"name": "SSO"}),
        ]:
            self.assertEqual(client.post(path, json=body, headers=OWNER).status_code, 403)
            wrong = {**WEB, "Origin": "https://example.org"}
            self.assertEqual(client.post(path, json=body, headers=wrong).status_code, 403)
            self.assertEqual(client.post(path, json=body, headers=WEB).status_code, 200)
        extension = {**WEB, "Origin": self.portal.EXTENSION}
        self.assertEqual(self.p.post(PORTAL + "bookmarks", headers=extension,
                                     json={"url": "https://example.org/browser"}).status_code, 200)
        self.assertEqual(self.a.post(ACCESS + "users", headers=extension, json={}).status_code, 403)


class Routing(unittest.TestCase):
    def test_proxy_scope_and_read_only_mounts(self):
        caddy = (ROOT / "deploy/portal.caddy").read_text()
        before, after = caddy.split("request_header -Authorization", 1)
        self.assertIn("forward_auth auth:9091", after)
        for marker, prefix, service in (("program", PORTAL, "maintenance"), ("accessProgram", ACCESS, "access")):
            block = before.split("@" + marker + " {", 1)[1].split("}", 1)[0]
            self.assertEqual(block.split(), ["path", prefix + "*", "header", "Authorization", "*"])
            handler = before.split("handle @" + marker + " {", 1)[1].split("}", 1)[0]
            self.assertIn(f"reverse_proxy {service}:8080", handler)
            for header in ("Cookie", "Remote-User"):
                self.assertIn("header_up -" + header, handler)
            for header in ("Remote-*", "Remote_*", "X-Forwarded-*", "X-Auth-*"):
                self.assertLess(before.index("request_header -" + header), before.index("handle @" + marker))
        compose = (ROOT / "docker-compose.yml").read_text().split("\nservices:\n")[1].split("\nnetworks:\n")[0]
        mounts = re.findall(r"^  (\w+):\n((?:    .*\n?)+)", compose, re.M)
        source = "./runtime/dot-admin.sha256:/run/dot-admin.sha256:ro"
        services = {name for name, cfg in mounts if source in cfg}
        self.assertTrue({"maintenance", "access"} <= services <= {"maintenance", "access", "events"})
        self.assertEqual(compose.count("/run/dot-admin.sha256"), len(services))


if __name__ == "__main__":
    unittest.main()
