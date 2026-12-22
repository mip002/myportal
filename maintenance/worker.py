"""Single fetcher with its own outbound network. Never holds a transaction during a fetch."""
import time
from urllib.parse import urlsplit
import uuid

from metadata import collect
import store as db


def step():
    with db.transaction(False) as c:
        row = c.execute("""SELECT l.id,l.url FROM portal_meta m JOIN on_links l ON l.id=m.id
                         WHERE m.fetch_status IN ('queued','retry') AND next_at<=?
                         ORDER BY next_at,l.id LIMIT 1""", (int(time.time()),)).fetchone()
        if not row:
            return False
    ident, url = row
    local = urlsplit(url).hostname == db.HOST
    if local:
        data = {"title": "", "description": "", "icon": None, "retry": False}
    else:
        data = collect(url)
    with db.transaction() as c:
        old = db.get(c, ident)
        if old["url"] != url:
            return True
        attempts = c.execute("SELECT attempts FROM portal_meta WHERE id=?", (ident,)).fetchone()[0] + 1
        ok = local or any(data[k] for k in ("title", "description", "icon"))
        status = "ok" if ok else "failed"
        next_at = 0
        if (data["retry"] or not ok) and attempts <= 3:
            status = "retry"
            next_at = int(time.time()) + (90, 900, 3600)[attempts - 1]
        c.execute("""UPDATE portal_meta SET page_title=?, page_description=?, icon=coalesce(?,icon),
                     fetch_status=?,attempts=?,next_at=? WHERE id=?""",
                  (data["title"] or old["page_title"], data["description"] or old["page_description"],
                   data["icon"], status, attempts, next_at, ident))
        # Never replace browser titles, edits or an already organized result.
        if (old["status"] == "pending" and not old["original_title"] and "title" not in old["locks"]
                and old["title"] == urlsplit(url).hostname[:200] and data["title"]):
            db.save(c, old, {"title": data["title"][:200]}, "metadata", uuid.uuid4().hex)
    return True


if __name__ == "__main__":
    while True:
        try:
            if not step():
                time.sleep(2)
        except Exception as exc:
            print("Metadata worker:", type(exc).__name__)
            time.sleep(15)
