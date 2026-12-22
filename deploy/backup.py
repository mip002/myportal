"""Back up SQLite and identity data on a running Linux deployment."""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

ROOT = Path(__file__).resolve().parents[1] / "runtime"


def backup(root):
    backups = root / "backups"
    target = backups / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    folder = Path(tempfile.mkdtemp(dir=backups, prefix=".partial-"))
    with (root / "identities/changes.lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in ("portal.env", "extension.pub", "auth/configuration.yml", "auth-secrets.json",
                     "tokens.json", "dot-admin.sha256", "healthcheck.env", "identities/owner.yml",
                     "identities/users.yml", "identities/friends.json", "identities/changes.lock"):
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            shutil.copyfile(root / name, path)
        for name in ("data/onenav.db3", "auth/db.sqlite3"):
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            uri = (root / name).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(path)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError(f"SQLite check failed for {name}")
    folder.rename(target)
    return target


if __name__ == "__main__":
    os.umask(0o077)
    print("Backup verified:", backup(ROOT))
