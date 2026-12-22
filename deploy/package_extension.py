"""Build the web assets and a host-specific unpacked extension and ZIP."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = "portal.example.invalid"
FILES = (
    "manifest.json", "worker.js", "icon16.png", "icon32.png", "icon48.png", "icon128.png",
    "popup.html", "popup.js", "popup.css", "README.md", "LICENSE", "start/index.html",
    "start/app.js", "start/bridge.js", "start/start.css", "start/editor.js", "start/editor.css",
    "start/library.js", "start/library.css",
)


def validate_host(host):
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"(?:{label}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]", host):
        raise ValueError("Expected a lowercase DNS name without scheme, port or path")
    return host


def public_key(path):
    # The unpacked extension needs a stable ID, not a private signing key.
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        private = subprocess.check_output(
            ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
            stderr=subprocess.DEVNULL)
        der = subprocess.check_output(["openssl", "pkey", "-pubout", "-outform", "DER"], input=private)
        with path.open("xb") as f:
            f.write(der)
    der = path.read_bytes()
    subprocess.run(["openssl", "pkey", "-pubin", "-inform", "DER", "-noout"], input=der, check=True)
    return der


def extension_id(der):
    alphabet = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
    return hashlib.sha256(der).hexdigest()[:32].translate(alphabet)


def build(host, key_path, root=ROOT):
    origin = "https://" + validate_host(host)
    key = public_key(key_path)
    payload = {}
    for name in FILES:
        path = root / "LICENSE" if name == "LICENSE" else root / "extension" / name
        if path.resolve() != path or not path.is_file():
            raise ValueError(name)
        raw = path.read_bytes()
        payload[name] = raw if name.endswith(".png") else raw.replace(EXAMPLE.encode(), host.encode())
    manifest = json.loads(payload["manifest.json"])
    version = manifest["version"]
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
        raise ValueError("Invalid version")
    if manifest["host_permissions"] != [origin + "/*"] or "key" in manifest:
        raise ValueError("Review extension permissions and key")
    manifest["key"] = base64.b64encode(key).decode("ascii")
    payload["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    for name, content in payload.items():
        folders = [root / "build/extension"]
        if name.startswith("start/"):
            folders.append(root / "maintenance")
        for folder in folders:
            path = folder / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)
    out = root / "maintenance/install/package"
    out.mkdir(exist_ok=True, parents=True)
    archive = out / "download.zip"
    with ZipFile(archive, "w") as z:
        for name, data in payload.items():
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(archive) as z:
        if z.namelist() != list(FILES) or any(z.read(name) != data for name, data in payload.items()):
            raise ValueError("ZIP verification failed")
    data = archive.read_bytes()
    info = dict(version=version, size=f"{len(data)/1024:.1f} KB", sha256=hashlib.sha256(data).hexdigest(),
                origin=origin, extension_id=extension_id(key))
    (out / "release.json").write_text(json.dumps(info), encoding="utf-8")
    (out / "README.md").write_bytes(payload["README.md"])
    print(f"Verified {len(FILES)} files, My Portal {version} ({info['size']})")
    return info


if __name__ == "__main__":
    if (ROOT / "runtime").exists():
        raise SystemExit("Use deploy/init.py to rebuild a deployment, or a fresh checkout for tests.")
    build(EXAMPLE, ROOT / "build/development.pub")
