"""Install only the pinned k6 binary after SHA256 verification (no system writes)."""

import hashlib
import io
import json
import os
import platform
import tarfile
import urllib.request
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
lock = json.loads((root / "engines/tools.lock.json").read_text())["k6"]
arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine())
key = platform.system().lower() + "-" + str(arch)
asset = lock["assets"].get(key)
if asset is None:
    raise SystemExit("unsupported smoke tool platform")
cache = root / ".local/toolchains" / asset["url"].rsplit("/", 1)[1]
cache.parent.mkdir(parents=True, exist_ok=True)
if not cache.exists() or hashlib.sha256(cache.read_bytes()).hexdigest() != asset["sha256"]:
    with urllib.request.urlopen(asset["url"], timeout=40) as response:
        data = response.read(100 * 1024 * 1024 + 1)
    if len(data) > 100 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != asset["sha256"]:
        raise SystemExit("k6 archive checksum mismatch")
    cache.write_bytes(data)
if asset["url"].endswith(".zip"):
    with zipfile.ZipFile(cache) as archive:
        members = [name for name in archive.namelist() if name.endswith("/k6")]
        if len(members) != 1:
            raise SystemExit("invalid k6 archive")
        binary = archive.read(members[0])
else:
    with tarfile.open(fileobj=io.BytesIO(cache.read_bytes())) as archive:
        members = [m for m in archive.getmembers() if m.isfile() and m.name.endswith("/k6")]
        if len(members) != 1:
            raise SystemExit("invalid k6 archive")
        binary = archive.extractfile(members[0]).read()
target = root / ".local/bin/k6"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_bytes(binary)
os.chmod(target, 0o755)
print("Verified k6 " + lock["version"] + " installed for " + key)
