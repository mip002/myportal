"""Initialize a Linux deployment once, or refresh its generated assets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile

from argon2 import PasswordHasher
import database
from package_extension import ROOT, build, validate_host

RUNTIME = ROOT / "runtime"
APP_UID, AUTH_UID = 10001, 10002


def write(path, value, uid=0, mode=0o600):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(value)
    os.chown(f.name, uid, uid)
    os.chmod(f.name, mode)
    os.replace(f.name, path)


def issue(folder, name):
    token = secrets.token_urlsafe(36)
    write(folder / "credentials" / (name + ".token"), token + "\n")
    return hashlib.sha256(token.encode()).hexdigest()


def create(folder, host, admin_api):
    for name, uid in (("data", APP_UID), ("auth", AUTH_UID), ("identities", AUTH_UID),
                      ("credentials", 0), ("backups", 0)):
        path = folder / name
        path.mkdir(mode=0o700)
        os.chown(path, uid, uid)
    write(folder / "portal.env", f"PORTAL_HOST={host}\n")
    password = secrets.token_urlsafe(24)
    write(folder / "credentials/admin.txt", password + "\n")
    owner = {"disabled": False, "displayname": "Admin", "password": PasswordHasher().hash(password),
             "email": "admin@" + host, "groups": ["owner"]}
    # JSON is also valid YAML. The access service writes the combined user file.
    for name in ("owner.yml", "users.yml"):
        write(folder / "identities" / name, json.dumps({"users": {"admin": owner}}), AUTH_UID)
    write(folder / "identities/friends.json", "{}", AUTH_UID)
    write(folder / "identities/changes.lock", "", AUTH_UID)
    write(folder / "tokens.json", json.dumps({k: issue(folder, k) for k in ("extension", "dot")}), APP_UID)
    admin = issue(folder, "dot-admin") if admin_api else ""
    # Both application UIDs read this verifier. The host parent directory is root-only.
    write(folder / "dot-admin.sha256", admin + "\n", mode=0o444)
    write(folder / "auth-secrets.json", json.dumps({k: secrets.token_hex(48) for k in ("SESSION", "ENCRYPTION")}))
    write(folder / "healthcheck.env", "X_AUTHELIA_HEALTHCHECK=1\nX_AUTHELIA_HEALTHCHECK_PATH=/auth\n", AUTH_UID)
    db = folder / "data/onenav.db3"
    database.create(db, host)
    os.chown(db, APP_UID, APP_UID)


def refresh(folder, host):
    config = (ROOT / "deploy/configuration.yml").read_text(encoding="utf-8")
    keys = json.loads((folder / "auth-secrets.json").read_text(encoding="utf-8"))
    for name in ("SESSION", "ENCRYPTION"):
        config = config.replace("__" + name + "__", keys[name])
    write(folder / "auth/configuration.yml", config.replace("__HOST__", host), AUTH_UID)
    build(host, folder / "extension.pub")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="DNS name on first run, e.g. portal.example.org")
    parser.add_argument("--enable-admin-api", action="store_true", help="Issue an optional MCP admin token on first run")
    args = parser.parse_args()
    if os.name != "posix" or os.geteuid() != 0:
        parser.error("Run as root on the Linux Docker host")
    os.umask(0o077)
    if RUNTIME.exists():
        if args.enable_admin_api:
            parser.error("--enable-admin-api is only available at initialization")
        for name in ("data/onenav.db3", "tokens.json", "dot-admin.sha256", "auth-secrets.json",
                     "identities/owner.yml", "identities/users.yml", "identities/friends.json",
                     "identities/changes.lock", "extension.pub", "portal.env", "healthcheck.env"):
            if not (RUNTIME / name).is_file():
                parser.error(f"Missing runtime/{name}. Restore the deployment before continuing.")
        host = validate_host((RUNTIME / "portal.env").read_text().strip().removeprefix("PORTAL_HOST="))
        if args.host and args.host != host:
            parser.error("Host differs from existing installation")
        refresh(RUNTIME, host)
        print("Configuration refreshed. Accounts, credentials and bookmarks preserved.")
    else:
        if not args.host:
            parser.error("--host is required for the first run")
        host = validate_host(args.host)
        folder = Path(tempfile.mkdtemp(dir=ROOT, prefix="runtime-"))
        create(folder, host, args.enable_admin_api)
        refresh(folder, host)
        folder.rename(RUNTIME)
        print("Created admin account. Read runtime/credentials/admin.txt as root.")


if __name__ == "__main__":
    main()
