"""Browser SSO and a dedicated administrator bearer credential for the access API."""
import hashlib
import hmac
import http.client
import json
from pathlib import Path
import re
from flask import Flask, Response, g, request, send_from_directory
from werkzeug.exceptions import HTTPException
import accounts as acl
from accounts import Invalid, check

HOST = acl.HOST
API = "/access-api/v1/"
DOT_ADMIN_FILE = Path("/run/dot-admin.sha256")
app = Flask(__name__,static_folder=None)
app.config["MAX_CONTENT_LENGTH"]=16384
app.json.ensure_ascii=False
acl.sync_provider(acl.read())


@app.errorhandler(Invalid)
def invalid(exc):
    return {"error":exc.text},exc.code


@app.errorhandler(HTTPException)
def http_error(exc):
    return {"error":"请求无效"},exc.code


def dot_admin(digest):
    # The access container does not need the extension or local dot verifiers.
    try:
        verifier = DOT_ADMIN_FILE.read_text(encoding="ascii").removesuffix("\n").lower()
    except (OSError, UnicodeError):
        return False
    return hmac.compare_digest(digest, verifier)


@app.before_request
def identity():
    auth = request.headers.get("Authorization")
    if auth is not None:
        check(request.url_rule and request.url_rule.rule.startswith(API), "凭据权限不足", 403)
        check(auth.startswith("Bearer ") and auth[7:], "凭据无效", 401)
        check(dot_admin(hashlib.sha256(auth[7:].encode()).hexdigest()), "凭据无效", 401)
        g.viewer = acl.who(acl.OWNER)
    elif request.endpoint=="health":
        check(request.remote_addr in ("127.0.0.1","::1"),"拒绝访问",403)
        return
    elif request.endpoint=="login":
        return
    else:
        g.viewer=acl.who(request.headers.get("Remote-User"))
    if request.endpoint in ("admin","users","change","reset"):
        check(g.viewer["owner"],"仅管理员可操作",403)
    if request.method in ("POST","PATCH"):
        if auth is None:
            check(request.headers.get("X-Portal")=="1" and request.headers.get("Origin")=="https://"+HOST,
                  "请从门户页面提交",403)
        g.data=request.get_json(silent=True)
        check(isinstance(g.data,dict))


@app.after_request
def secure(response):
    response.headers["Cache-Control"]="private, no-store"
    response.headers["Content-Security-Policy"]="default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response


@app.get("/health")
def health():
    acl.read()
    return "ok"


@app.post("/auth/api/firstfactor")
def login():
    # Authelia authenticates the password and owns the cookie. Change only the login alias.
    # The upstream, hostname and path are fixed. Do not log bodies, cookies or credentials.
    origin=request.headers.get("Origin")
    check(origin in (None,"https://"+HOST),"拒绝跨站请求",403)
    check(request.headers.get("Sec-Fetch-Site","same-origin") in ("same-origin","none"),"拒绝跨站请求",403)
    data=request.get_json(silent=True)
    check(isinstance(data,dict) and isinstance(data.get("username"),str) and isinstance(data.get("password"),str))
    alias=data["username"].strip().lower()
    if alias!=acl.OWNER:
        user=acl.read().get(alias)
        data["username"]=user["principal"] if user and user["enabled"] else "unknown"
    else:
        data["username"]=acl.OWNER
    forwarded={k:request.headers[k] for k in ("Cookie","User-Agent","Accept","Origin","Referer",
        "X-Forwarded-For","X-Forwarded-Host","X-Forwarded-Proto","X-Requested-With","Sec-Fetch-Site") if k in request.headers}
    forwarded.update({"Content-Type":"application/json","Host":HOST})
    c=http.client.HTTPConnection("auth",9091,timeout=12)
    try:
        c.request("POST","/auth/api/firstfactor",json.dumps(data).encode(),headers=forwarded)
        r=c.getresponse()
        headers=[(k,v) for k,v in r.getheaders() if k.lower() in ("set-cookie","content-type","location","retry-after","www-authenticate")]
        return Response(r.read(),r.status,headers)
    except (OSError,http.client.HTTPException):
        raise Invalid("登录服务暂时不可用",503) from None
    finally:
        c.close()


@app.get("/check/<ident>")
def authorize(ident):
    if any(t["id"]==ident for t in g.viewer["tools"]):
        return "",204
    return Response('''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>没有访问权限</title><h1>尚未获授权</h1><p>请联系管理员开通此工具。</p><a href="/shared/?denied=1">返回我的工具</a></html>''',
        status=403,mimetype="text/html")


@app.get("/people/")
def admin():
    return send_from_directory("ui","index.html")


@app.get("/shared/")
@app.get("/shared/<name>")
def shared(name="index.html"):
    check(name in ["index.html","app.js","app.css"],"未找到文件",404)
    return send_from_directory("ui",name)


@app.get(API+"me")
def me():
    return g.viewer


@app.route(API+"users",methods=["GET","POST"])
def users():
    if request.method=="POST":
        return acl.mutate(g.data.get("username"),"create",g.data)
    return {"tools":acl.TOOLS,"users":[acl.public(name,friend) for name,friend in acl.read().items()]}


@app.patch(API+"users/<name>")
def change(name):
    return acl.mutate(name,"configure",g.data)


@app.post(API+"users/<name>/reset")
def reset(name):
    return acl.mutate(name,"reset",g.data)
