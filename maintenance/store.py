"""Only this service writes bookmark fields. One transaction covers OneNav and the undo log."""
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

DB = os.environ.get("PORTAL_DB", "/data/onenav.db3")
RULES = json.loads(Path(__file__).with_name("rules.json").read_text(encoding="utf-8"))
EDIT = {"title", "description", "category_id"}
HOST = os.environ.get("PORTAL_HOST", "portal.example.invalid")
TOOLS_URL = f"https://{HOST}/shared/"
SELECT = """
 SELECT l.id,l.url,l.title,coalesce(l.description,'') description,l.fid category_id,
        m.note,m.status,m.locks,m.version,m.original_title,m.page_title,m.page_description,
        m.fetch_status,l.add_time created_at,coalesce(nullif(l.up_time,''),l.add_time) updated_at
 FROM on_links l JOIN portal_meta m ON m.id=l.id
"""


class Invalid(Exception):
    def __init__(self, message, code=400):
        self.message = message
        self.code = code
        super().__init__(message)


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()


def check(valid, message="请求数据格式有误", code=400):
    if not valid:
        raise Invalid(message, code)


def string(value, size, optional=False):
    check(isinstance(value, str))
    value = value.strip()
    check((optional or len(value)) and len(value) <= size and not re.search(r"[\0-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", value),
          f"请检查内容，最多可输入 {size} 个字符")
    return value


def positive(n):
    check(type(n) is int and 0 < n < (1 << 63))
    return n


@contextmanager
def transaction(write=True):
    con = sqlite3.connect(Path(DB).resolve().as_uri() + "?mode=rw", uri=True, timeout=8)
    con.row_factory = sqlite3.Row
    try:
        with con:
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield con
    finally:
        con.close()


def init():
    with transaction() as c:
        check(c.execute("SELECT 1 FROM on_categorys WHERE id=1 AND name='待整理'").fetchone(), "找不到收件分类")
        c.execute("""CREATE TABLE IF NOT EXISTS portal_meta (
           id INTEGER PRIMARY KEY, original_title TEXT NOT NULL, note TEXT DEFAULT '',
           locks TEXT DEFAULT '[]', status TEXT DEFAULT 'pending', version INTEGER DEFAULT 1,
           page_title TEXT DEFAULT '', page_description TEXT DEFAULT '', icon BLOB,
           fetch_status TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, next_at INTEGER DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS portal_history (
           id INTEGER PRIMARY KEY, bookmark_id INTEGER, title TEXT, batch_id TEXT, actor TEXT,
           before TEXT, after TEXT, created_at INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS portal_batch ON portal_history(batch_id)")
        c.execute("""CREATE TABLE IF NOT EXISTS portal_category_display (
                   category_id INTEGER PRIMARY KEY, location TEXT NOT NULL CHECK(location IN ('profile','hidden')))""")
        c.execute("""CREATE TABLE IF NOT EXISTS portal_category_history (
                   batch_id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, actions TEXT NOT NULL,
                   original TEXT NOT NULL, result TEXT NOT NULL, undone_by TEXT)""")
        c.execute("""INSERT OR IGNORE INTO portal_meta(id, original_title, status, locks, fetch_status)
                   SELECT id,title,'done',?,'ok' FROM on_links""", (json.dumps(sorted(EDIT)),))


def rowdict(row):
    b = dict(row)
    b["locks"] = json.loads(b["locks"])
    for key in ["created_at", "updated_at"]:
        b[key] = iso(b[key])
    return b


def get(c, ident):
    row = c.execute(SELECT + " WHERE l.id=?", (positive(ident),)).fetchone()
    check(row, "未找到这条收藏", 404)
    return rowdict(row)


def state(c, pending=False):
    where = " WHERE m.status='pending'" if pending else ""
    order = " ORDER BY l.id" if pending else " ORDER BY l.id DESC"
    return {"bookmarks": [rowdict(b) for b in c.execute(SELECT + where + order)],
            "categories": category_names(c, "available" if pending else "all"),
            "category_count": c.execute("SELECT count(*) FROM on_categorys").fetchone()[0],
            "inbox_id": 1, "rules": RULES}


def category(c, body):
    check(body.keys() == {"name"})
    name = string(body["name"], 40)
    existing = c.execute("SELECT id,name FROM on_categorys WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    if existing:
        return {"category": dict(existing), "duplicate": True}
    ident = c.execute("INSERT INTO on_categorys (name,add_time,property,font_icon) VALUES (?,?,1,'')",
                      (name, int(time.time()))).lastrowid
    return {"category": {"id": ident, "name": name}, "duplicate": False}


def category_names(c, location):
    where = {"all": "1", "available": "coalesce(d.location,'rail') <> 'hidden'",
             "rail": "d.location IS NULL", "profile": "d.location='profile'"}[location]
    return [dict(r) for r in c.execute("""SELECT k.id,k.name FROM on_categorys k
        LEFT JOIN portal_category_display d ON d.category_id=k.id
        WHERE """ + where + " ORDER BY k.weight DESC,k.id")]


def category_rows(c):
    return {str(r["id"]): dict(r) for r in c.execute("""SELECT k.*,coalesce(d.location,'rail') location
            FROM on_categorys k LEFT JOIN portal_category_display d ON k.id=d.category_id
            ORDER BY k.weight DESC,k.id""")}


def category_overview(c):
    rows = category_rows(c)
    groups = {r["id"]: dict(id=r["id"], name=r["name"], weight=r["weight"], location=r["location"],
                             bookmark_ids=[], locked_ids=[]) for r in rows.values()}
    members = []
    for r in c.execute("""SELECT l.id,l.fid,m.version,m.locks FROM on_links l
                          JOIN portal_meta m ON m.id=l.id ORDER BY l.id"""):
        members.append(tuple(r))
        group = groups[r["fid"]]
        group["bookmark_ids"].append(r["id"])
        if "category_id" in json.loads(r["locks"]):
            group["locked_ids"].append(r["id"])
    revision = hashlib.sha256(json.dumps([rows, members], sort_keys=True).encode()).hexdigest()[:24]
    return dict(revision=revision, categories=list(groups.values()), bookmarks=len(members))


def category_log(c):
    return [dict(batch_id=r["batch_id"], created_at=iso(r["created_at"]), actions=json.loads(r["actions"]),
                 undone_by=r["undone_by"]) for r in c.execute("""SELECT batch_id,created_at,actions,undone_by
                 FROM portal_category_history ORDER BY rowid DESC LIMIT 20""")]


def set_location(c, cid, value):
    check(value in ("rail", "profile", "hidden"), "无效的分类位置")
    c.execute("DELETE FROM portal_category_display WHERE category_id=?", (cid,))
    if value != "rail":
        c.execute("INSERT INTO portal_category_display VALUES(?,?)", (cid, value))


def remove_empty(c, cid):
    check(not c.execute("SELECT 1 FROM on_links WHERE fid=?", (cid,)).fetchone(), "分类仍有书签，请先移动或合并", 409)
    check(not c.execute("""SELECT 1 FROM on_categorys WHERE fid=?
              UNION ALL SELECT 1 FROM on_shares WHERE cid=? LIMIT 1""", (cid, cid)).fetchone(),
          "分类仍有子分类或分享引用", 409)
    set_location(c, cid, "rail")
    c.execute("DELETE FROM on_categorys WHERE id=?", (cid,))


def category_action(c, op, moved, batch):
    check(isinstance(op, dict))
    action = op.get("action")
    cid = positive(op.get("id"))
    check(c.execute("SELECT 1 FROM on_categorys WHERE id=?", (cid,)).fetchone(), "源分类不存在", 409)
    base = {"action", "id"}
    if action == "edit":
        check(base < op.keys() <= base | {"name", "location", "weight"})
        if "name" in op:
            name = string(op["name"], 40)
            check(cid != 1 or name == "待整理", "待整理为系统分类，不能改名", 409)
            check(not c.execute("SELECT 1 FROM on_categorys WHERE name=? COLLATE NOCASE AND id<>?",
                                (name, cid)).fetchone(), "分类名称已存在", 409)
            c.execute("UPDATE on_categorys SET name=? WHERE id=?", (name, cid))
        if "location" in op:
            set_location(c, cid, op["location"])
        if "weight" in op:
            weight = op["weight"]
            check(type(weight) is int and -999 <= weight <= 999, "排序权重应为 -999 到 999 的整数")
            c.execute("UPDATE on_categorys SET weight=? WHERE id=?", (weight, cid))
        return
    check(action in ("merge", "move", "delete"))
    check(cid != 1 or action == "move", "待整理为系统分类，不能删除或合并到其他分类", 409)
    if action == "delete":
        check(op.keys() == base)
    else:
        check(op.keys() == base | ({"target_id", "bookmark_ids"} if action == "move" else {"target_id"}))
        target = positive(op["target_id"])
        check(target != cid and c.execute("SELECT 1 FROM on_categorys WHERE id=?", (target,)).fetchone(),
              "目标分类不存在或与来源相同", 409)
        ids = (op["bookmark_ids"] if action == "move" else
               [r[0] for r in c.execute("SELECT id FROM on_links WHERE fid=? ORDER BY id", (cid,))])
        check(isinstance(ids, list) and (action == "merge" or 1 <= len(ids) <= 500))
        for ident in ids:
            old = get(c, ident)
            check(ident not in moved and old["category_id"] == cid, "书签不在原分类或重复移动", 409)
            check("category_id" not in old["locks"], f"书签 {ident} 已锁定分类", 409)
            save(c, old, {"category_id": target}, "categories", batch)
            moved.add(ident)
    if action != "move":
        remove_empty(c, cid)


def manage_categories(c, data, preview):
    check(data.keys() == {"revision", "actions"})
    actions = data["actions"]
    check(isinstance(actions, list) and 1 <= len(actions) <= 50)
    check(data["revision"] == category_overview(c)["revision"], "分类或书签已更改，请重新读取分类", 409)
    batch, moved = uuid.uuid4().hex, set()
    before = category_rows(c)
    c.execute("SAVEPOINT category_changes")
    try:
        for op in actions:
            category_action(c, op, moved, batch)
        after = category_rows(c)
        changed = {k: v for k, v in before.items() if v != after.get(k)}
        check(changed or moved, "本次操作未改变任何分类", 409)
        result = dict(category_overview(c), preview=preview, moved_ids=sorted(moved),
                      removed_ids=sorted(int(k) for k in before.keys() - after.keys()))
        if not preview:
            c.execute("""INSERT INTO portal_category_history(batch_id,created_at,actions,original,result)
                         VALUES(?,?,?,?,?)""", (batch, int(time.time()), json.dumps(actions),
                         json.dumps(changed), json.dumps({k: after.get(k) for k in changed})))
            result["batch_id"] = batch
        return result
    finally:
        if preview:
            c.execute("ROLLBACK TO category_changes")
        c.execute("RELEASE category_changes")


def restore_categories(c, row, new_batch):
    check(not row["undone_by"], "该分类批次已恢复", 409)
    current = category_rows(c)
    before = json.loads(row["original"])
    expected = json.loads(row["result"])
    check(all(current.get(k) == v for k, v in expected.items()), "分类已有后续修改，不能恢复", 409)
    # Release names together before restoring a chain of renames or a merged category.
    for key, value in expected.items():
        if value:
            c.execute("UPDATE on_categorys SET name=? WHERE id=?", (uuid.uuid4().hex, value["id"]))
    for key, old in before.items():
        location = old.pop("location")
        check(not c.execute("SELECT 1 FROM on_categorys WHERE name=? COLLATE NOCASE", (old["name"],)).fetchone(),
              "原分类名已被占用，不能恢复", 409)
        if expected[key]:
            c.execute("UPDATE on_categorys SET name=?,weight=? WHERE id=?", (old["name"], old["weight"], old["id"]))
        else:
            columns = [r[1] for r in c.execute("PRAGMA table_info(on_categorys)") if r[1] in old]
            slots = ",".join("?" for _ in columns)
            c.execute(f"INSERT INTO on_categorys ({','.join(columns)}) VALUES ({slots})", tuple(old[k] for k in columns))
        set_location(c, old["id"], location)
    for old in before.values():
        if old.get("fid"):
            check(c.execute("SELECT 1 FROM on_categorys WHERE id=?", (old["fid"],)).fetchone(),
                  "原父分类已不存在，请先恢复父分类", 409)
    c.execute("UPDATE portal_category_history SET undone_by=? WHERE batch_id=?", (new_batch, row["batch_id"]))


def bookmark_url(value):
    url = string(value, 4096)
    try:
        parts = urlsplit(url)
        check(parts.scheme in ("http", "https") and parts.hostname and parts.username is None
              and not re.search(r"[\s\\]", url) and parts.port != 0
              and not re.search(r'[<>"^|%]', parts.hostname), "仅支持有效的 HTTP 或 HTTPS 地址")
    except ValueError:
        raise Invalid("网址格式有误") from None
    return url


def add(c, body):
    check(body.keys() <= {"url", "title", "note", "description", "category_id"})
    url = bookmark_url(body.get("url"))
    title = string(body.get("title", ""), 200, True)
    note = string(body.get("note", ""), 500, True)
    description = string(body.get("description", ""), 1000, True)
    cid = positive(body.get("category_id", 1))
    check(c.execute("SELECT 1 FROM on_categorys WHERE id=?", (cid,)).fetchone(), "分类不存在", 409)
    # Exact comparison deliberately retains query order, case, fragments and trailing slashes.
    old = c.execute("SELECT id FROM on_links WHERE url=?", (url,)).fetchone()
    if old:
        return {"bookmark": get(c, old[0]), "duplicate": True}
    now = int(time.time())
    locks = ["category_id"] if cid != 1 else []
    if description:
        locks.append("description")
    ident = c.execute("""INSERT INTO on_links (fid,title,url,description,add_time,up_time,property,font_icon,url_standby)
                         VALUES (?,?,?,?,?,?,1,'','')""",
                      (cid, title or urlsplit(url).hostname[:200], url, description, now, now)).lastrowid
    c.execute("INSERT INTO portal_meta(id,original_title,note,status,locks) VALUES(?,?,?,?,?)",
              (ident, title, note, "done" if cid != 1 else "pending", json.dumps(locks)))
    return {"bookmark": get(c, ident), "duplicate": False}


def snapshot(b):
    return {k: b[k] for k in ["title", "description", "category_id", "locks", "status", "url", "note"]}


def save(c, old, patch, actor, batch):
    before = snapshot(old)
    after = {**before, **patch}
    if before == after:
        return old
    now = int(time.time())
    ident = old["id"]
    check(c.execute("SELECT 1 FROM on_categorys WHERE id=?", (positive(after["category_id"]),)).fetchone(),
          "分类不存在", 409)
    if after["url"] != before["url"]:
        # Undo may also change the URL. Recheck uniqueness and re-fetch the old address on restore.
        check(before["url"] != TOOLS_URL, "内置工具的网址不能修改", 409)
        check(not c.execute("SELECT 1 FROM on_links WHERE url=?", (after["url"],)).fetchone(),
              "该网址已收藏", 409)
        c.execute("""UPDATE portal_meta SET icon=NULL,page_title='',page_description='',
                     fetch_status='queued',attempts=0,next_at=0 WHERE id=?""", (ident,))
    c.execute("UPDATE on_links SET title=?,description=?,fid=?,url=?,up_time=? WHERE id=?",
              (after["title"], after["description"], after["category_id"], after["url"], now, ident))
    c.execute("UPDATE portal_meta SET locks=?,status=?,note=?,version=version+1 WHERE id=?",
              (json.dumps(after["locks"]), after["status"], after["note"], ident))
    c.execute("""INSERT INTO portal_history(bookmark_id,title,batch_id,actor,before,after,created_at)
                 VALUES(?,?,?,?,?,?,?)""",
              (ident, after["title"], batch, actor, json.dumps(before), json.dumps(after), now))
    return get(c, ident)


def update(c, ident, data, actor, batch):
    old = get(c, ident)
    check(positive(data.get("version")) == old["version"], "收藏已更改，请刷新后重试", 409)
    auto = actor == "dot"
    check(data.keys() <= EDIT | ({"version", "id"} if auto else {"version", "locks", "status", "url", "note"}))
    patch = {k: data[k] for k in EDIT & data.keys()}
    if "title" in patch:
        patch["title"] = string(patch["title"], 200)
    if "description" in patch:
        patch["description"] = string(patch["description"], 1000, True)
    if "category_id" in patch:
        positive(patch["category_id"])
    changed = {k for k in patch if patch[k] != old[k]}
    if auto:
        check(old["status"] == "pending", "只允许整理待处理的收藏", 409)
        check(not changed.intersection(old["locks"]), "字段已由用户锁定", 409)
        patch["status"] = "done"
    else:
        if "url" in data:
            patch["url"] = bookmark_url(data["url"])
        if "note" in data:
            patch["note"] = string(data["note"], 500, True)
        locks = data.get("locks", list(set(old["locks"]) | changed))
        check(isinstance(locks, list) and all(isinstance(k, str) and k in EDIT for k in locks))
        patch["locks"] = sorted(set(locks))
        patch["status"] = data.get("status", old["status"])
        check(patch["status"] in ("pending", "done"))
    return save(c, old, patch, actor, batch)


def organize(c, data):
    check(data.keys() == {"changes"} and isinstance(data["changes"], list) and 1 <= len(data["changes"]) <= 30)
    batch = uuid.uuid4().hex
    ids = []
    for item in data["changes"]:
        check(isinstance(item, dict) and item.get("id") not in ids)
        ids.append(update(c, item.get("id"), item, "dot", batch)["id"])
    return {"batch_id": batch, "ids": ids}


def decode_history(r):
    return {**dict(r), "before": json.loads(r["before"]), "after": json.loads(r["after"]),
            "created_at": iso(r["created_at"])}


def history(c, dot):
    where = " WHERE actor='dot'" if dot else ""
    rows = [decode_history(r) for r in c.execute("SELECT * FROM portal_history" + where + " ORDER BY id DESC")]
    if dot:
        # The legacy client has no permission to read URLs or notes once a bookmark is organized.
        for row in rows:
            for field in ("before", "after"):
                row[field].pop("url", None)
                row[field].pop("note", None)
    return {"history": rows}


def restore(c, actor, ident=None, batch=None):
    query, value = ("id", positive(ident)) if ident is not None else ("batch_id", batch)
    rows = c.execute("SELECT * FROM portal_history WHERE " + query + "=? ORDER BY id DESC", (value,)).fetchall()
    category_batch = c.execute("SELECT * FROM portal_category_history WHERE batch_id=?", (batch,)).fetchone()
    check(rows or category_batch, "找不到修改记录", 404)
    new_batch = uuid.uuid4().hex
    if category_batch:
        check(actor == "user", "无权撤回分类操作", 403)
        restore_categories(c, category_batch, new_batch)
    for row in rows:
        h = decode_history(row)
        check(actor == "user" or h["actor"] == "dot", "无权恢复人工修改", 403)
        check(h["actor"] != "categories" or category_batch, "分类调整请按批次恢复", 409)
        old = get(c, h["bookmark_id"])
        # Older batches never stored URL or note. They cannot change those fields on restore.
        expected = {"url": old["url"], "note": old["note"], **h["after"]}
        check(snapshot(old) == expected, "存在后续修改，本次未恢复任何收藏", 409)
        save(c, old, h["before"], "restore", new_batch)
    return {"batch_id": new_batch, "restored": len(rows)}
