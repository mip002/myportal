"""Create the small subset of OneNav-compatible tables used by My Portal."""
from contextlib import closing
import sqlite3
import time


def create(path, host):
    # Do not initialize over a backup or a live database.
    with path.open("xb"):
        pass
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            BEGIN;
            CREATE TABLE on_categorys (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
                weight INTEGER NOT NULL DEFAULT 0, add_time INTEGER NOT NULL,
                property INTEGER NOT NULL DEFAULT 1, font_icon TEXT DEFAULT '',
                fid INTEGER NOT NULL DEFAULT 0, description TEXT DEFAULT '', up_time TEXT DEFAULT '');
            CREATE TABLE on_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT, fid INTEGER NOT NULL, title TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE, description TEXT DEFAULT '', add_time INTEGER NOT NULL,
                up_time TEXT DEFAULT '', property INTEGER NOT NULL DEFAULT 1, font_icon TEXT DEFAULT '',
                url_standby TEXT DEFAULT '', weight INTEGER DEFAULT 0, click INTEGER DEFAULT 0);
            CREATE TABLE on_shares (id INTEGER PRIMARY KEY, cid INTEGER NOT NULL);
            CREATE TABLE portal_category_display (
                category_id INTEGER PRIMARY KEY,
                location TEXT NOT NULL CHECK(location IN ('profile','hidden')));
            INSERT INTO portal_category_display VALUES(1,'profile'), (2,'profile');
        """)
        now = int(time.time())
        db.executemany("INSERT INTO on_categorys(id,name,add_time) VALUES (?,?,?)",
                       [(1, "待整理", now), (2, "我的工具", now)])
        db.execute("INSERT INTO on_links(id,fid,title,url,add_time) VALUES(1,2,?,?,?)",
                   ("我的工具", f"https://{host}/shared/", now))
