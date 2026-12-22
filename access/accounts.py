"""Owner-controlled friend ACL. A fresh internal principal makes stale sessions powerless."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import secrets
import time
import fcntl

from argon2 import PasswordHasher
import yaml

HOME = Path(os.getenv("IDENTITY_HOME", "/identities"))
DB = HOME / "friends.json"
PROVIDER = HOME / "users.yml"
OWNER = "admin"
HOST = os.environ.get("PORTAL_HOST", "portal.example.invalid")
TOOLS = json.loads(Path(__file__).with_name("tools.json").read_text(encoding="utf-8"))
IDS = {t["id"] for t in TOOLS}
assert len(IDS)==len(TOOLS) and all(t["path"] == "/apps/"+t["id"]+"/" for t in TOOLS)


class Invalid(Exception):
    def __init__(self, text="请检查输入内容", code=400):
        self.text, self.code = text, code
        super().__init__(text)


def check(test, message="请检查输入内容", code=400):
    if not test:
        raise Invalid(message, code)


def read():
    return json.loads(DB.read_text(encoding="utf-8"))


def durable(path, data):
    temp = path.with_suffix(".tmp-" + secrets.token_hex(6))
    with temp.open("x", encoding="utf-8") as f:
        os.chmod(temp, 0o600)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    fd = os.open(HOME, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_provider(users):
    owner = yaml.safe_load((HOME / "owner.yml").read_text())["users"][OWNER]
    provider = {OWNER: owner}
    for name, friend in users.items():
        if friend["enabled"]:
            provider[friend["principal"]] = {
                "displayname":friend["display_name"], "email":name+"@"+HOST,
                "password":friend["digest"], "groups":["friends"], "disabled":False,
            }
    rendered = yaml.safe_dump({"users":provider}, allow_unicode=True, sort_keys=False)
    if PROVIDER.exists():
        if rendered == PROVIDER.read_text():
            return
        # Authelia has a short file watcher cooldown. Space consecutive version changes.
        delay = PROVIDER.stat().st_mtime + 1 - time.time()
        if delay > 0:
            time.sleep(min(delay, 1))
    durable(PROVIDER, rendered)


@contextmanager
def edit():
    with (HOME / "changes.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = DB.read_text()
        users = json.loads(old)
        yield users
        durable(DB, json.dumps(users,ensure_ascii=False))
        try:
            sync_provider(users)
        except BaseException:
            durable(DB, old)
            sync_provider(json.loads(old))
            raise


def who(principal):
    if principal == OWNER:
        return {"username":OWNER, "display_name":"Admin", "owner":True, "tools":TOOLS}
    for name, friend in read().items():
        if friend["enabled"] and friend["principal"] == principal:
            return {"username":name,"display_name":friend["display_name"],"owner":False,
                    "tools":[t for t in TOOLS if t["id"] in friend["tools"]]}
    raise Invalid("此账号已停用或登录已失效，请重新登录",403)


def public(name, friend):
    return {"username":name,**{k:friend[k] for k in ["display_name","enabled","tools","created_at"]}}


def grants(items):
    check(isinstance(items, list) and all(isinstance(t,str) and t in IDS for t in items),"工具不存在")
    return sorted(set(items))


def mutate(name, action, body):
    check(isinstance(name,str) and re.fullmatch(r"[a-z][a-z0-9_-]{2,31}", name),
          "用户名以小写字母开头，使用 3 至 32 个小写字母、数字、短横线或下划线")
    check(name not in {OWNER,"admin","owner","root","system","authelia"} and not name.startswith("uid-"),
          "该用户名由系统保留",403)
    with edit() as users:
        if action == "create":
            check(body.keys()=={"username","display_name","tools"})
            check(name not in users, "该用户名已经存在",409)
            label = body["display_name"]
            check(isinstance(label,str) and 0<len(label.strip())<=40 and label.strip().isprintable(),
                  "请填写 1 至 40 个字符的显示名")
            users[name] = {"display_name":label.strip(),"enabled":True,"tools":grants(body["tools"]),
                           "created_at":datetime.now(timezone.utc).isoformat()}
        check(name in users,"没有找到这个账号",404)
        friend = users[name]
        if action=="configure":
            check(body.keys()=={"tools","enabled"} and type(body["enabled"]) is bool)
            if friend["enabled"] != body["enabled"]:
                friend["principal"]="uid-"+secrets.token_hex(16)
            friend.update(tools=grants(body["tools"]),enabled=body["enabled"])
            return {"user":public(name,friend)}
        check(action=="create" or (action=="reset" and not body))
        password = secrets.token_urlsafe(21)
        friend.update(digest=PasswordHasher().hash(password),principal="uid-"+secrets.token_hex(16))
        return {"username":name,"password":password}
