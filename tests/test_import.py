"""Offline tests against disposable SQLite files and synthetic bookmarks."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import import_shortcuts as migration

db = migration.store


def sample(n=0, **changes):
    return {**dict(url=f"https://example.org/路径?a={n}&b=two%20words#B",
                   title=" Original ", label="Short title", note=" Original note ",
                   description="New description", group="Original group", category="研究", pin=True),
            **changes}


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(tmp) / "synthetic.sqlite"
        self.enterContext(patch.object(db, "DB", str(self.path)))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network access")))
        with sqlite3.connect(self.path) as c:
            c.executescript("""
                CREATE TABLE on_categorys(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE,
                    add_time TEXT, weight INTEGER DEFAULT 0, property INTEGER, font_icon TEXT,
                    fid INTEGER DEFAULT 0);
                CREATE TABLE on_links(id INTEGER PRIMARY KEY, url TEXT UNIQUE, fid INTEGER, title TEXT,
                    description TEXT, add_time TEXT, up_time TEXT, property INTEGER, font_icon TEXT,
                    url_standby TEXT, weight INTEGER DEFAULT 0, click INTEGER DEFAULT 0);
                CREATE TABLE on_shares(id INTEGER PRIMARY KEY, cid INTEGER);
                INSERT INTO on_categorys(id,name,property,weight) VALUES(1,'待整理',1,90),(2,'我的工具',1,100);
            """)
            c.execute("""INSERT INTO on_links(id,fid,title,url,property,add_time)
                         VALUES(1,2,'工具',?,1,'100')""", (db.TOOLS_URL,))
        c.close()
        db.init()
        migration.startpage.init()

    def cli(self, rows, *args, success=True):
        stream = io.StringIO()
        raw = json.dumps(rows, ensure_ascii=False).encode("utf-8")
        with redirect_stdout(stream), patch.object(sys, "argv", ["import_shortcuts.py", *args]), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))):
            self.assertEqual(migration.main(), 0 if success else 1)
        output = stream.getvalue()
        for private in ["Original", "Short title", "example.org", "New description", "路径"]:
            self.assertNotIn(private, output)
        return json.loads(output)

    def snapshot(self):
        c = sqlite3.connect(self.path)
        try:
            return list(c.iterdump())
        finally:
            c.close()

    def test_cli_dry_run_apply_retry_and_exact_urls(self):
        rows = [sample(url=db.TOOLS_URL), sample(1), sample(1, category="应忽略", label="ignored"),
                sample(2, category="生活", pin=False), sample(1, url=sample(1)["url"].lower())]
        expected = hashlib.sha256("\n".join(r["url"] for r in rows).encode()).hexdigest()
        before = self.snapshot()
        preview = self.cli(rows)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(self.snapshot(), before)
        result = self.cli(rows, "--apply")
        for report in [preview, result]:
            self.assertEqual(report["urls_sha256"], expected)
            self.assertEqual(report["stored_urls_sha256"], expected)
            self.assertEqual((report["input_count"], report["inserted"], report["skipped"]), (5, 3, 2))
            self.assertEqual(report["created_categories"], 2)
            self.assertEqual(report["category_counts"], {"2": 1, "3": 3, "4": 1})
            self.assertTrue(report["pins_seeded"])
        with db.transaction(False) as c:
            self.assertEqual(db.get(c, 1)["title"], "工具")
            b = db.get(c, 2)
            self.assertEqual((b["title"], b["original_title"], b["note"], b["description"]),
                             ("Short title", " Original ", " Original note ", "New description"))
            self.assertEqual((b["status"], b["fetch_status"], b["locks"]), ("done", "ok", ["title"]))
            self.assertFalse(db.state(c, pending=True)["bookmarks"])
            self.assertFalse(c.execute("SELECT 1 FROM on_links WHERE property<>1").fetchone())
            self.assertEqual([tuple(r) for r in c.execute("SELECT name,property FROM on_categorys WHERE id>2 ORDER BY id")],
                             [("研究", 1), ("生活", 1)])
            self.assertEqual(json.loads(c.execute("SELECT pins FROM portal_start").fetchone()[0]), [2, 4, 1])
            mapping = list(c.execute("""SELECT link_id,source_group FROM portal_import_items
                                        WHERE batch_id=? ORDER BY position""", (result["batch_id"],)))
            self.assertEqual([tuple(r) for r in mapping], [(i, "Original group") for i in [1, 2, 2, 3, 4]])
        saved = self.snapshot()
        again = self.cli(rows, "--apply")
        self.assertEqual((again["inserted"], again["skipped"], again["batch_id"]), (0, 5, None))
        self.assertEqual(self.snapshot(), saved)

    def test_rollback_restores_pins_but_not_other_settings_or_shared_data(self):
        with db.transaction() as c:
            db.category(c, {"name": "已有"})
            db.add(c, {"url": sample(0)["url"], "title": "keep"})
        rows = [sample(), sample(1, category="已有"), sample(2)]
        batch = migration.run(rows, apply=True)["batch_id"]
        with db.transaction() as c:
            c.execute("UPDATE portal_start SET theme='ink',version=version+1")
            c.execute("UPDATE portal_meta SET icon=X'FF' WHERE id=3")
            db.add(c, {"url": sample(3)["url"], "title": "after"})
        saved = self.snapshot()
        self.assertEqual(self.cli(None, "--rollback", batch)["removed"], 2)
        self.assertEqual(self.snapshot(), saved)
        undo = self.cli(None, "--rollback", batch, "--apply")
        self.assertEqual((undo["removed"], undo["removed_categories"], undo["pins_restored"]), (2, 1, True))
        self.assertTrue(self.cli(None, "--rollback", batch, "--apply")["already_rolled_back"])
        with db.transaction(False) as c:
            self.assertEqual([r[0] for r in c.execute("SELECT title FROM on_links ORDER BY id")], ["工具", "keep", "after"])
            self.assertEqual([r[0] for r in c.execute("SELECT id FROM portal_meta ORDER BY id")], [1, 2, 5])
            self.assertEqual(tuple(c.execute("SELECT pins,seeded,theme FROM portal_start").fetchone()),
                             ("[1]", 0, "ink"))
            self.assertEqual(c.execute("SELECT name FROM on_categorys WHERE id=3").fetchone()[0], "已有")

    def test_conflicts_never_leave_partial_rollback(self):
        batch = migration.run([sample(1), sample(2, category="生活")], apply=True)["batch_id"]
        for sql in [
            "UPDATE on_links SET weight=5 WHERE id=3",
            "UPDATE portal_meta SET note='changed' WHERE id=3",
            "UPDATE portal_start SET seeded=2",
            "UPDATE portal_start SET pins='[3,2,1]'",
            "UPDATE on_categorys SET name='renamed' WHERE id=4",
            "INSERT INTO on_shares(cid) VALUES(4)",
            "INSERT INTO on_categorys(name,fid) VALUES('sub',4)",
            "INSERT INTO on_links(url,fid) VALUES('https://example.net',4)",
        ]:
            with self.subTest(sql=sql):
                backup = self.path.read_bytes()
                with db.transaction() as c:
                    c.execute(sql)
                before = self.snapshot()
                with self.assertRaises(db.Invalid):
                    migration.run(rollback_id=batch, apply=True)
                self.assertEqual(self.snapshot(), before)
                self.path.write_bytes(backup)
        with db.transaction() as c:
            db.update(c, 3, {"version": 1, "title": "changed"}, "user", "later")
        with self.assertRaises(db.Invalid):
            migration.run(rollback_id=batch, apply=True)

    def test_explicit_pins_survive_and_new_pin_blocks_removal(self):
        with db.transaction() as c:
            c.execute("UPDATE portal_start SET pins='[]',seeded=2")
        result = migration.run([sample()], apply=True)
        self.assertFalse(result["pins_seeded"])
        self.assertEqual(result["pin_count"], 0)
        with db.transaction() as c:
            c.execute("UPDATE portal_start SET pins='[2]'")
        with self.assertRaises(db.Invalid):
            migration.run(rollback_id=result["batch_id"], apply=True)

    def test_reject_invalid_without_writing_or_logging_bookmarks(self):
        before = self.snapshot()
        for rows in [[], {}, [sample(), sample(1, pin="no")], [sample(url=" https://example.org/")],
                     [sample(), sample(url="file:///ignored")], [sample(), sample(url="http://u:p@example.org")],
                     [sample(i) for i in range(501)]]:
            self.assertIn("error", self.cli(rows, "--apply", success=False))
            self.assertEqual(self.snapshot(), before)

    def test_large_import_and_independent_batches(self):
        rows = [sample(i, pin=(i % 100 == 0)) for i in range(1200)]
        first = migration.run(rows, apply=True)
        second = migration.run([sample(1201, category="第二批")], apply=True)
        self.assertEqual((first["inserted"], first["pin_count"]), (1200, 13))
        self.assertFalse(second["pins_seeded"])
        self.assertEqual(migration.run(rollback_id=first["batch_id"], apply=True)["removed"], 1200)
        with db.transaction(False) as c:
            self.assertEqual([r[0] for r in c.execute("SELECT id FROM on_links ORDER BY id")], [1, 1202])
            self.assertEqual(db.get(c, 1202)["url"], sample(1201)["url"])


if __name__ == "__main__":
    unittest.main()
