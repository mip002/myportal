import hashlib
import hmac
import html
import io
import json
import os
from pathlib import Path
import uuid

from flask import Flask, Response, g, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException
from PIL import Image, ImageDraw

import store as db
import startpage
from store import check, Invalid, transaction

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
app.json.ensure_ascii = False
TOKENS = json.loads(Path(os.environ.get("PORTAL_KEYS", "/run/tokens.json")).read_text())
DOT_ADMIN_FILE = Path("/run/dot-admin.sha256")
BASE = "/portal-api/v1/"
HOST = "https://" + db.HOST
db.init()
startpage.init()
app.register_blueprint(startpage.bp)


@app.errorhandler(Invalid)
def invalid(exc):
    return {"error": exc.message}, exc.code


@app.errorhandler(HTTPException)
def http_error(exc):
    return {"error": "请求无效" if exc.code != 404 else "未找到该资源"}, exc.code


def dot_admin(digest):
    # A missing or malformed optional mount must never enable the admin token.
    try:
        verifier = DOT_ADMIN_FILE.read_text(encoding="ascii").removesuffix("\n").lower()
    except (OSError, UnicodeError):
        return False
    return hmac.compare_digest(digest, verifier)


@app.before_request
def authorized():
    auth = request.headers.get("Authorization")
    if auth is not None:
        # Never combine a program credential with a cookie or trusted SSO header.
        check(request.url_rule and request.url_rule.rule.startswith(BASE), "凭据权限不足", 403)
        check(auth.startswith("Bearer ") and auth[7:], "凭据无效", 401)
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()
        g.actor = next((a for a in ["extension", "dot"] if hmac.compare_digest(digest, TOKENS[a])), None)
        if g.actor is None:
            check(dot_admin(digest), "凭据无效", 401)
            g.actor = "user"
        else:
            allowed = {"add"} if g.actor == "extension" else {"pending", "organize", "category", "history", "restore_batch"}
            check(request.endpoint in allowed, "凭据权限不足", 403)
    elif request.endpoint == "health":
        check(request.remote_addr in ("127.0.0.1", "::1"), "拒绝访问", 403)
        return
    else:
        check(request.headers.get("Remote-User") == "admin", "请登录", 401)
        g.actor = "user"
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("Origin")
            allowed = origin == HOST or (origin == EXTENSION and request.endpoint in {
                "startpage.update", "add", "edit", "retry", "category", "manage_categories",
                "restore_one", "restore_batch"})
            check(request.headers.get("X-Portal") == "1" and allowed,
                  "请从门户页面提交", 403)
    if request.method in ("POST", "PATCH"):
        if request.endpoint == "startpage.update":
            request.max_content_length = 3 * 1024 * 1024
        g.data = request.get_json(silent=True)
        check(isinstance(g.data, dict), "请提交 JSON 对象")


@app.after_request
def headers(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
                                                   "base-uri 'none'; form-action 'self'; img-src 'self' data:")
    if hasattr(g, 'nonce'):
        response.headers["Content-Security-Policy"] += (
            f"; script-src 'nonce-{g.nonce}'; style-src 'nonce-{g.nonce}'")
    return response


@app.get("/health")
def health():
    with transaction(False) as c:
        c.execute("SELECT id FROM portal_meta LIMIT 1")
    return "ok"


@app.get("/manage")
@app.get("/manage/")
@app.get("/manage/index.html")
def legacy_manager():
    ident = request.args.get("edit", type=int)
    if ident and 0 < ident < 2**63:
        return redirect(f"/?edit={ident}")
    return redirect("/?add=1" if request.args.get("add") == "1" else "/?library=1")


@app.get("/nav")
@app.get("/nav/")
def legacy_home():
    return redirect("/")


INSTALL = Path(__file__).parent / "install"
PACKAGE = INSTALL / "package"
RELEASE = json.loads((PACKAGE / "release.json").read_text(encoding="utf-8"))
if RELEASE["origin"] != HOST:
    raise RuntimeError("Extension package was built for a different portal")
EXTENSION = "chrome-extension://" + RELEASE["extension_id"]
INSTALL_PAGE = (INSTALL / "index.html").read_text(encoding="utf-8")
for key in ("version", "size", "sha256"):
    INSTALL_PAGE = INSTALL_PAGE.replace("@" + key.upper() + "@", html.escape(RELEASE[key]))


@app.get("/extension/")
@app.get("/extension/<name>")
def extension_download(name="index.html"):
    if name == "index.html":
        return INSTALL_PAGE
    if name == "download.zip":
        return send_from_directory(PACKAGE, "download.zip", as_attachment=True,
                                   download_name=f"My-Portal-{RELEASE['version']}.zip",
                                   mimetype="application/zip", etag=RELEASE['sha256'])
    if name == "README.md":
        return send_from_directory(PACKAGE, "README.md", as_attachment=True,
                                   download_name="My-Portal-README.md", mimetype="text/markdown")
    check(name in {"install.js", "install.css"}, "未找到该文件", 404)
    return send_from_directory(INSTALL, name)


def bundled_start():
    folder = Path(__file__).parent / "start"
    def read(name):
        return (folder / name).read_text(encoding="utf-8")
    # Keep scripts static. Only escaped JSON goes into the inert template.
    page = read("index.html")
    for name in ("start.css", "library.css", "editor.css"):
        page = page.replace(f'<link rel="stylesheet" href="{name}">',
                            '<style nonce="__NONCE__">' + read(name) + '</style>')
    for name in ("bridge.js", "editor.js", "library.js", "app.js"):
        page = page.replace(f'<script defer src="{name}"></script>', '')
        page = page.replace('</body>', '<script nonce="__NONCE__">' + read(name) + '</script></body>')
    return page.replace('<body>', '<body><template id="seed">__SEED__</template>')


START_PAGE = bundled_start()


@app.get("/")
@app.get("/<name>")
def home(name="index.html"):
    check(name in {"index.html", "start.css", "app.js", "bridge.js", "editor.js", "editor.css",
                   "library.js", "library.css"}, "未找到该文件", 404)
    if name == 'index.html':
        if "c" in request.args or "asset" in request.args:
            return redirect("/?library=1" if request.args.get("c") == "admin" else "/")
        g.nonce = uuid.uuid4().hex
        seed = html.escape(app.json.dumps(startpage.snapshot(preview=True), separators=(',',':')), quote=False)
        return START_PAGE.replace('__NONCE__',g.nonce).replace('__SEED__',seed)
    return send_from_directory("start", name)


@app.get(BASE + "state")
def state():
    with transaction(False) as c:
        return db.state(c)


@app.get(BASE + "editor")
@app.get(BASE + "editor/<int:ident>")
def editor(ident=None):
    with transaction(False) as c:
        item = db.get(c, ident) if ident is not None else None
        if item:
            item = {k: item[k] for k in ("id", "title", "url", "note", "description", "category_id",
                                         "version", "locks", "status", "fetch_status")}
        return {"bookmark": item, "categories": db.category_names(c, "all"), "inbox_id": 1}


@app.get(BASE + "pending")
def pending():
    with transaction(False) as c:
        return db.state(c, pending=True)


@app.post(BASE + "categories")
def category():
    with transaction() as c:
        return db.category(c, g.data)


@app.get(BASE + "categories")
def categories():
    with transaction(False) as c:
        return dict(db.category_overview(c), history=db.category_log(c))


@app.post(BASE + "categories/preview")
@app.post(BASE + "categories/manage")
def manage_categories():
    with transaction() as c:
        return db.manage_categories(c, g.data, preview=request.path.endswith("/preview"))


@app.post(BASE + "bookmarks")
def add():
    with transaction() as c:
        if g.actor == "extension":
            check(g.data.keys() <= {"url", "title", "note"}, "凭据权限不足", 403)
        result = db.add(c, g.data)
        if g.actor == "extension":
            result["bookmark"] = {"id": result["bookmark"]["id"]}
        return result


@app.patch(BASE + "bookmarks/<int:ident>")
def edit(ident):
    with transaction() as c:
        return {"bookmark": db.update(c, ident, g.data, "user", uuid.uuid4().hex)}


@app.post(BASE + "bookmarks/<int:ident>/retry")
def retry(ident):
    with transaction() as c:
        item = db.get(c, ident)
        check(item["url"] != db.TOOLS_URL, "内置工具不需要抓取")
        c.execute("UPDATE portal_meta SET fetch_status='queued', attempts=0, next_at=0 WHERE id=?", (ident,))
        return {"ok": True}


@app.post(BASE + "batch")
def organize():
    with transaction() as c:
        return db.organize(c, g.data)


@app.get(BASE + "history")
def history():
    with transaction(False) as c:
        return db.history(c, g.actor == "dot")


@app.post(BASE + "history/<int:ident>/restore")
def restore_one(ident):
    with transaction() as c:
        return db.restore(c, g.actor, ident=ident)


@app.post(BASE + "batches/<batch>/restore")
def restore_batch(batch):
    with transaction() as c:
        return db.restore(c, g.actor, batch=batch)


def fallback():
    icon = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(icon)
    pen.rounded_rectangle((1, 1, 62, 62), radius=15, fill="#e4efec")
    pen.polygon([(21, 15), (43, 15), (43, 49), (32, 41), (21, 49)], fill="#216554")
    out = io.BytesIO()
    icon.save(out, "PNG")
    return out.getvalue()


DEFAULT_ICON = fallback()


@app.get("/icons/<int:ident>")
def icon(ident):
    with transaction(False) as c:
        item = c.execute("SELECT icon FROM portal_meta WHERE id=?", (db.positive(ident),)).fetchone()
        check(item, "未找到图标", 404)
        return Response(item[0] or DEFAULT_ICON, mimetype="image/png")
