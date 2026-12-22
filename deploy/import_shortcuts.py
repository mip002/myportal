"""Offline JSON bookmark import. Run inside the initialized maintenance container.

    docker compose exec -T maintenance python -I /service/import_shortcuts.py < bookmarks.json
    docker compose exec -T maintenance python -I /service/import_shortcuts.py --rollback BATCH_ID

Both commands simulate the full transaction unless --apply is supplied. The URL
digest is SHA-256 of the original UTF-8 URLs, in order, separated by a single LF.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import uuid

# The read-only service image and the source checkout have different layouts.
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here if here == Path("/service") else here.parent / "maintenance"))
import startpage
import store
from store import check


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def validate(rows):
    check(isinstance(rows, list) and rows, "请输入非空的收藏数组")
    for pos, row in enumerate(rows, 1):
        try:
            check(isinstance(row, dict) and type(row.get("pin")) is bool)
            check(row.keys() <= {"url", "title", "label", "note", "description", "category", "group", "pin"})
            for key, limit in (("url", 4096), ("label", 200), ("category", 40)):
                check(store.string(row.get(key), limit) == row[key])
            for key, limit in (("title", 4096), ("group", 1000), ("note", 4096), ("description", 1000)):
                value = row.get(key, "")
                store.string(value, limit, True)
                check(len(value) <= limit)
        except store.Invalid:
            raise store.Invalid(f"第 {pos} 条的字段或长度无效") from None


def ensure_tables(c):
    # sqlite3.executescript would silently commit the current transaction.
    c.execute("""CREATE TABLE IF NOT EXISTS portal_import_batches (
              batch_id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, rolled_back_at INTEGER,
              input_count INTEGER NOT NULL, inserted INTEGER NOT NULL, created_categories INTEGER NOT NULL,
              urls_sha256 TEXT NOT NULL, seeded_pins TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS portal_import_items (
              batch_id TEXT NOT NULL, position INTEGER NOT NULL, link_id INTEGER NOT NULL,
              source_group TEXT NOT NULL, inserted INTEGER NOT NULL, fingerprint TEXT,
              PRIMARY KEY(batch_id,position))""")
    c.execute("""CREATE TABLE IF NOT EXISTS portal_import_categories (
              batch_id TEXT NOT NULL, category_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
              PRIMARY KEY(batch_id,category_id))""")


def fingerprint(c, ident, category=False):
    # Icon files are disposable cache entries, filled separately after the migration.
    sql = "SELECT * FROM on_categorys WHERE id=?" if category else "SELECT * FROM on_links WHERE id=?"
    row = c.execute(sql, (ident,)).fetchone()
    check(row, "导入记录已不存在，无法回滚", 409)
    fields = [dict(row)]
    if not category:
        meta = c.execute("SELECT * FROM portal_meta WHERE id=?", (ident,)).fetchone()
        check(meta, "导入记录的元数据已丢失", 409)
        fields.append({key: meta[key] for key in meta.keys() if key != "icon"})
    return digest(json.dumps(fields, sort_keys=True))


def import_rows(c, rows):
    # Plan categories from the first occurrence of each name, skipping groups
    # that consist solely of URLs already present in the database.
    seen, needed = set(), set()
    for row in rows:
        url = row["url"]
        if url not in seen and not c.execute("SELECT 1 FROM on_links WHERE url=?", (url,)).fetchone():
            needed.add(row["category"])
        seen.add(url)
    categories, created = {}, []
    for name in dict.fromkeys(row["category"] for row in rows):
        if name not in needed:
            continue
        result = store.category(c, {"name": name})
        cid = result["category"]["id"]
        check(c.execute("SELECT property FROM on_categorys WHERE id=?", (cid,)).fetchone()[0] == 1,
              "目标分类不是私有分类，已取消导入", 409)
        categories[name] = cid
        if not result["duplicate"]:
            created.append(cid)

    items, pinned, counts = [], {}, {}
    inserted = 0
    for pos, row in enumerate(rows, 1):
        try:
            result = store.add(c, {"url": row["url"], "title": row["label"]})
        except store.Invalid:
            raise store.Invalid(f"第 {pos} 条网址或标题无效") from None
        ident = result["bookmark"]["id"]
        new = not result["duplicate"]
        if new:
            inserted += 1
            cid = categories[row["category"]]
            c.execute("UPDATE on_links SET fid=?,description=? WHERE id=?",
                      (cid, row.get("description", ""), ident))
            # Never put an imported URL on the metadata worker's queue at commit.
            c.execute("""UPDATE portal_meta SET original_title=?,note=?,locks='["title"]',
                         status='done',fetch_status='ok' WHERE id=?""",
                      (row.get("title", ""), row.get("note", ""), ident))
        else:
            cid = result["bookmark"]["category_id"]
        counts[cid] = counts.get(cid, 0) + 1
        items.append((pos, ident, row.get("group", ""), int(new), fingerprint(c, ident) if new else None))
        if row["pin"] and ident != 1:
            pinned[ident] = None

    ids = [*pinned, 1]
    seeded = bool(pinned) and startpage.seed_pins(c, ids)
    batch = uuid.uuid4().hex if inserted or seeded else None
    original = digest("\n".join(row["url"] for row in rows))
    stored = digest("\n".join(c.execute("SELECT url FROM on_links WHERE id=?", (item[1],)).fetchone()[0]
                             for item in items))
    check(stored == original, "原始网址与入库网址不一致", 409)
    if batch:
        ensure_tables(c)
        c.execute("""INSERT INTO portal_import_batches
                  (batch_id,created_at,input_count,inserted,created_categories,urls_sha256,seeded_pins)
                  VALUES(?,?,?,?,?,?,?)""",
                  (batch, int(time.time()), len(rows), inserted, len(created), original,
                   json.dumps(ids) if seeded else None))
        c.executemany("INSERT INTO portal_import_items VALUES(?,?,?,?,?,?)",
                      ((batch, *item) for item in items))
        c.executemany("INSERT INTO portal_import_categories VALUES(?,?,?)",
                      ((batch, cid, fingerprint(c, cid, category=True)) for cid in created))
    pins = c.execute("SELECT pins FROM portal_start WHERE id=1").fetchone()[0]
    return dict(operation="import", batch_id=batch, input_count=len(rows), inserted=inserted,
                skipped=len(rows) - inserted, urls_sha256=original, stored_urls_sha256=stored,
                category_counts=counts, created_categories=len(created), pins_seeded=seeded,
                pin_count=len(json.loads(pins)))


def rollback(c, batch):
    check(re.fullmatch("[0-9a-f]{32}", batch), "批次 ID 无效")
    ensure_tables(c)
    info = c.execute("SELECT * FROM portal_import_batches WHERE batch_id=?", (batch,)).fetchone()
    check(info, "找不到导入批次", 404)
    if info["rolled_back_at"] is not None:
        return dict(operation="rollback", batch_id=batch, already_rolled_back=True, removed=0)
    links = dict(c.execute("""SELECT link_id,fingerprint FROM portal_import_items
                            WHERE batch_id=? AND inserted=1""", (batch,)))
    cats = dict(c.execute("""SELECT category_id,fingerprint FROM portal_import_categories
                           WHERE batch_id=?""", (batch,)))
    check(len(links) == info["inserted"] and len(cats) == info["created_categories"]
          and 1 not in links and not {1, 2}.intersection(cats), "批次记录不完整", 409)
    for ident, expected in links.items():
        check(fingerprint(c, ident) == expected, "导入的收藏已被修改，拒绝整批回滚", 409)
    check(not c.execute("""SELECT 1 FROM portal_history h JOIN portal_import_items i
                           ON h.bookmark_id=i.link_id WHERE i.batch_id=? AND i.inserted=1 LIMIT 1""",
                        (batch,)).fetchone(), "导入的收藏已有后续修改记录", 409)
    if info["seeded_pins"]:
        check(startpage.undo_seed(c, json.loads(info["seeded_pins"])), "首页固定顺序已改变", 409)
    pins = c.execute("SELECT pins FROM portal_start WHERE id=1").fetchone()[0]
    check(not links.keys() & set(json.loads(pins)), "首页正在使用导入的收藏", 409)
    c.executemany("DELETE FROM portal_meta WHERE id=?", ((i,) for i in links))
    c.executemany("DELETE FROM on_links WHERE id=?", ((i,) for i in links))
    for cid, expected in cats.items():
        check(fingerprint(c, cid, category=True) == expected, "导入的分类已被修改", 409)
        check(not c.execute("""SELECT 1 FROM on_links WHERE fid=? UNION ALL
                               SELECT 1 FROM on_categorys WHERE fid=? UNION ALL
                               SELECT 1 FROM on_shares WHERE cid=? LIMIT 1""", (cid, cid, cid)).fetchone(),
              "导入的分类已被其他数据引用", 409)
        c.execute("DELETE FROM on_categorys WHERE id=?", (cid,))
    c.execute("UPDATE portal_import_batches SET rolled_back_at=? WHERE batch_id=?", (int(time.time()), batch))
    return dict(operation="rollback", batch_id=batch, removed=len(links), removed_categories=len(cats),
                pins_restored=bool(info["seeded_pins"]), urls_sha256=info["urls_sha256"])


def run(rows=None, *, apply=False, rollback_id=None):
    if rollback_id is None:
        validate(rows)
    with store.transaction() as c:
        tools_url = c.execute("SELECT url FROM on_links WHERE id=1").fetchone()
        check(tools_url and tools_url[0] == store.TOOLS_URL, "未找到“我的工具”入口，已停止", 409)
        result = rollback(c, rollback_id) if rollback_id is not None else import_rows(c, rows)
        if not apply:
            c.rollback()
    return dict(result, dry_run=not apply)


def main():
    parser = argparse.ArgumentParser(description="导入或回滚私有收藏，默认只模拟")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--rollback", metavar="BATCH_ID")
    args = parser.parse_args()
    try:
        rows = None if args.rollback is not None else json.load(sys.stdin.buffer)
        reply = run(rows, apply=args.apply, rollback_id=args.rollback)
    except store.Invalid as exc:
        reply = {"error": exc.message}
    except (ValueError, TypeError, UnicodeError, sqlite3.Error, OSError, RecursionError):
        reply = {"error": "无法读取数据或完成数据库事务，未提交"}
    print(json.dumps(reply, ensure_ascii=False))
    return 1 if "error" in reply else 0


if __name__ == "__main__":
    sys.exit(main())
