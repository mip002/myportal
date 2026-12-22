import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import store as db


class Bookmarks(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path=Path(tmp.name)/"scratch.db3"
        swap=patch.object(db,"DB",str(path))
        swap.start()
        self.addCleanup(swap.stop)
        c=sqlite3.connect(path)
        c.executescript("""
            CREATE TABLE on_categorys(id INTEGER PRIMARY KEY,name TEXT,add_time TEXT,weight INTEGER,property INTEGER,font_icon TEXT);
            INSERT INTO on_categorys(id,name) VALUES(1,'待整理'),(2,'我的工具');
            CREATE TABLE on_links(id INTEGER PRIMARY KEY,url TEXT UNIQUE,fid INTEGER,title TEXT,description TEXT,add_time TEXT,
                             up_time TEXT,property INTEGER,font_icon TEXT,url_standby TEXT,weight INTEGER DEFAULT 3);
        """)
        c.close()
        db.init()
        with db.transaction() as c:
            for suffix in ["A","a"]:
                db.add(c,{"url":"https://example.com/?q="+suffix,"title":"title","note":"private"})
            c.execute("UPDATE on_links SET url_standby='backup', weight=15")

    def test_exact_duplicate(self):
        with db.transaction() as c:
            result=db.add(c,{"url":"https://example.com/?q=A","title":"new"})
            self.assertTrue(result["duplicate"])
            self.assertEqual(result["bookmark"]["title"],"title")
            self.assertEqual(len(db.state(c)["bookmarks"]),2)

    def test_add_classified_or_described(self):
        with db.transaction() as c:
            url = "https://example.com/manual"
            book = db.add(c, {"url": url, "category_id": 2, "description": " 手写 ", "note": "备注"})["bookmark"]
            self.assertEqual((book["category_id"], book["status"], book["fetch_status"]), (2, "done", "queued"))
            self.assertEqual(book["locks"], ["category_id", "description"])
            self.assertEqual((book["description"], book["note"]), ("手写", "备注"))
            self.assertEqual(db.add(c, {"url": url, "category_id": 1, "description": "覆盖"}),
                             {"bookmark": book, "duplicate": True})
            pending = db.add(c, {"url": url + "/next", "description": "保留", "category_id": 1})["bookmark"]
            self.assertEqual((pending["status"], pending["locks"]), ("pending", ["description"]))
            with self.assertRaises(db.Invalid):
                db.organize(c, {"changes": [{"id": pending["id"], "version": 1, "description": "覆盖"}]})
            simple = db.add(c, {"url": url + "/empty", "description": "  "})["bookmark"]
            self.assertEqual((simple["status"], simple["locks"]), ("pending", []))
            for data in ({"category_id": 42}, {"category_id": True}, {"description": "x" * 1001}):
                with self.assertRaises(db.Invalid):
                    db.add(c, {"url": url + "/bad", **data})

    def test_url_edit_and_restore_reset_metadata(self):
        new = "https://example.org/路径?b=1&a=A#x"
        with db.transaction() as c:
            old = db.get(c, 1)
            cached = """UPDATE portal_meta SET icon=X'01',page_title='stale',page_description='cached',
                        fetch_status='retry',attempts=3,next_at=123 WHERE id=1"""
            fields = "SELECT icon,page_title,page_description,fetch_status,attempts,next_at FROM portal_meta WHERE id=1"
            c.execute(cached)
            edited = db.update(c, 1, {"version": 1, "url": new, "note": "  "}, "user", "edit")
            self.assertEqual((edited["url"], edited["note"], edited["locks"], edited["version"]), (new, "", [], 2))
            self.assertEqual(tuple(c.execute(fields).fetchone()), (None, "", "", "queued", 0, 0))
            entry = db.history(c, False)["history"][0]
            self.assertEqual(entry["before"], db.snapshot(old))
            self.assertEqual(entry["after"], db.snapshot(edited))
            c.execute(cached)
            with self.assertRaises(db.Invalid):
                db.update(c, 1, {"version": 1, "note": "stale"}, "user", "stale")
            self.assertEqual(db.restore(c, "user", ident=entry["id"])["restored"], 1)
            restored = db.get(c, 1)
            self.assertEqual(db.snapshot(restored), db.snapshot(old))
            self.assertEqual(restored["version"], 3)
            self.assertEqual(tuple(c.execute(fields).fetchone()), (None, "", "", "queued", 0, 0))

    def test_note_and_unchanged_url_preserve_caches_and_locks(self):
        with db.transaction() as c:
            tool = db.add(c, {"url": db.TOOLS_URL, "category_id": 2})["bookmark"]
            c.execute("UPDATE portal_meta SET icon=X'09',fetch_status='ok',page_title='cached' WHERE id=?", (tool["id"],))
            item = db.update(c, tool["id"], {"version": 1, "url": db.TOOLS_URL, "note": " 新备注 "}, "user", "note")
            self.assertEqual((item["note"], item["status"], item["locks"]), ("新备注", "done", ["category_id"]))
            self.assertEqual((item["page_title"], item["fetch_status"]), ("cached", "ok"))
            self.assertEqual(c.execute("SELECT icon FROM portal_meta WHERE id=?", (tool["id"],)).fetchone()[0], bytes([9]))
            with self.assertRaises(db.Invalid):
                db.update(c, tool["id"], {"version": 2, "url": "https://example.com/new"}, "user", "tools_url")
            db.restore(c, "user", batch="note")
            self.assertEqual(db.get(c, tool["id"])["note"], "")

    def test_rejected_edits_and_undo_url_conflict(self):
        with db.transaction() as c:
            first, second = db.get(c, 1), db.get(c, 2)
            for url in ("", "ftp://invalid.example", "http://bad user", "https://example.com:99999",
                        "javascript:alert(1)", "https://user:pass@example.com/", second["url"]):
                with self.subTest(url=url), self.assertRaises(db.Invalid):
                    db.update(c, 1, {"version": 1, "url": url}, "user", "bad")
            for bad in ({"note": "x" * 501}, {"note": None}, {"locks": ["url"]}, {"locks": ["note"]}):
                with self.assertRaises(db.Invalid):
                    db.update(c, 1, {"version": 1, **bad}, "user", "bad")
            self.assertEqual(db.get(c, 1), first)
            self.assertEqual(db.history(c, False)["history"], [])
            changed = db.update(c, 1, {"version": 1, "url": "https://example.org"}, "user", "changed")
            db.add(c, {"url": first["url"]})
            with self.assertRaises(db.Invalid) as conflict:
                db.restore(c, "user", batch="changed")
            self.assertEqual(conflict.exception.code, 409)
            self.assertEqual(db.get(c, 1), changed)

    def test_old_dot_snapshots_restore_without_new_fields(self):
        with db.transaction() as c:
            original = db.get(c, 1)
            batch = db.organize(c, {"changes": [{"id": 1, "version": 1, "title": "整理"}]})["batch_id"]
            entry = db.history(c, True)["history"][0]
            for side in ("before", "after"):
                self.assertFalse({"url", "note"} & entry[side].keys())
            # Emulate the exact format persisted before URL and note editing was available.
            c.execute("UPDATE portal_history SET before=?,after=? WHERE batch_id=?",
                      (json.dumps(entry["before"]), json.dumps(entry["after"]), batch))
            self.assertEqual(db.restore(c, "dot", batch=batch)["restored"], 1)
            self.assertEqual(db.snapshot(db.get(c, 1)), db.snapshot(original))

    def test_batch_rollback_and_locks(self):
        with db.transaction() as c:
            b=db.update(c,2,{"version":1,"title":"手动"},"user","a")
            self.assertEqual(b["locks"],["title"])
        for change in ({"title":"no","version":2},{"description":"stale","version":1}):
            with self.assertRaises(db.Invalid), db.transaction() as c:
                db.organize(c,{"changes":[{"id":1,"version":1,"title":"rollback"},{"id":2,**change}]})
        with db.transaction(False) as c:
            self.assertEqual(db.get(c,1)["title"],"title")
            self.assertEqual(db.get(c,2)["title"],"手动")
            self.assertEqual(db.history(c,True)["history"],[])

    def test_preserve_other_fields_and_undo(self):
        with db.transaction() as c:
            batch=db.organize(c,{"changes":[{"id":i,"version":1,"title":"ok","category_id":2} for i in (1,2)]})["batch_id"]
            self.assertEqual(len(db.state(c,True)["bookmarks"]),0)
            self.assertEqual(tuple(c.execute("SELECT weight,url_standby,property FROM on_links LIMIT 1").fetchone()),
                             (15,"backup",1))
            self.assertEqual(db.restore(c,"dot",batch=batch)["restored"],2)
            self.assertEqual(len(db.state(c,True)["bookmarks"]),2)

    def test_conflicting_undo_is_atomic(self):
        with db.transaction() as c:
            batch=db.organize(c,{"changes":[{"id":i,"version":1,"title":"ok"} for i in (1,2)]})["batch_id"]
            db.update(c,1,{"version":2,"description":"new"},"user","b")
        with self.assertRaises(db.Invalid),db.transaction() as c:
            db.restore(c,"user",batch=batch)
        with db.transaction(False) as c:
            self.assertEqual(db.get(c,2)["title"],"ok")
            self.assertEqual(db.get(c,1)["description"],"new")

    def test_denied_fields(self):
        for key in ["url","property","url_standby","weight","locks","note"]:
            with self.assertRaises(db.Invalid),db.transaction() as c:
                db.organize(c,{"changes":[{"id":1,"version":1,key: "x"}]})
        for url in ("file:///etc/hosts","javascript:alert(1)","http://user:pass@example.com"):
            with self.assertRaises(db.Invalid),db.transaction() as c:
                db.add(c,{"url":url})
