"""Offline first-run and package isolation checks."""
import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from zipfile import ZipFile

from deploy import database
from deploy import package_extension as package


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host = "bookmarks.example.org"

    def test_new_database_only_has_the_local_tools_entry(self):
        path = self.root / "test.db3"
        database.create(path, self.host)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT id,name FROM on_categorys ORDER BY id").fetchall(),
                             [(1, "待整理"), (2, "我的工具")])
            self.assertEqual(db.execute("SELECT fid,url FROM on_links").fetchall(),
                             [(2, f"https://{self.host}/shared/")])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            database.create(path, self.host)
        self.assertEqual(path.read_bytes(), original)

    def test_host_has_no_scheme_userinfo_path_or_config_syntax(self):
        self.assertEqual(package.validate_host(self.host), self.host)
        for host in ("", "localhost", "a..example", "a-.example", "https://portal.example",
                     "a@b.example", "host.example:80", "a.example/\n{}", "*.example", "127.0.0.1"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                package.validate_host(host)

    def test_archive_is_bound_to_one_deployment(self):
        src = self.root / "extension"
        shutil.copytree(package.ROOT / "extension", src)
        shutil.copyfile(package.ROOT / "LICENSE", self.root / "LICENSE")
        (src / ".env").write_text("exclude-this-fixture")
        key = self.root / "test.pub"
        release = package.build(self.host, key, self.root)
        archive = self.root / "maintenance/install/package/download.zip"
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), release["sha256"])
        with ZipFile(archive) as z:
            self.assertEqual(z.namelist(), list(package.FILES))
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["host_permissions"], ["https://bookmarks.example.org/*"])
            self.assertEqual(base64.b64decode(manifest["key"]), key.read_bytes())
            self.assertEqual(package.extension_id(key.read_bytes()), release["extension_id"])
            for name in z.namelist():
                data = z.read(name)
                self.assertNotIn(b"exclude-this-fixture", data)
                self.assertNotIn(package.EXAMPLE.encode(), data)
                if name.startswith("start/"):
                    self.assertEqual(data, (self.root / "maintenance" / name).read_bytes())
        self.assertEqual(release, package.build(self.host, key, self.root))
        self.assertNotEqual(release["extension_id"], package.extension_id(
            package.public_key(self.root / "other.pub")))
