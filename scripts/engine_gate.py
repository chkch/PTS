"""Shared loopback fixture lifecycle for the P07 and P10 gates."""

import json
import platform
import re
import selectors
import ssl
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

from pts_platform.engines.models import RESERVED
from pts_platform.engines.tls import authority_pem

ROOT = Path(__file__).resolve().parents[1]
K6 = ROOT / ".local/bin/k6"
# The official Go 1.26 build ignores SSL_CERT_FILE on macOS. Linux honors it directly.
K6_TLS = ROOT / ".local/bin/go1.27/k6" if platform.system() == "Darwin" else K6
HOST = "mac" if platform.system() == "Darwin" else platform.system().lower()


def tls_engine_note():
    if not K6_TLS.is_file():
        command = "scripts/build-k6-go127.sh" if K6_TLS != K6 else "make smoke-tools"
        raise SystemExit(f"TLS engine missing. Run {command} first.")
    version = subprocess.check_output([K6_TLS, "version"], text=True, timeout=10).strip()
    return f"{version} ({K6_TLS.relative_to(ROOT)})"


@contextmanager
def mock_session(run_root, binary, *, secure):
    """Start the selected fixture and always reap it, including on startup failures."""
    flags = ["-tls"] if secure else []
    with (
        (run_root / (binary + "".join(flags) + ".stderr.log")).open("wb") as log,
        subprocess.Popen(
            [ROOT / ".local/bin" / binary, *flags], stdout=subprocess.PIPE, stderr=log
        ) as process,
    ):
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=5):
                    raise RuntimeError("MOCK_START_TIMEOUT")
                announce = json.loads(process.stdout.readline(65536))
            scheme = "https" if secure else "http"
            origin = announce["address"]
            port = re.fullmatch(scheme + r"://127\.0\.0\.1:([1-9][0-9]{3,4})", origin)
            if not port or not 1024 <= int(port[1]) <= 65535 or int(port[1]) in RESERVED:
                raise RuntimeError("MOCK_ADDRESS_INVALID")
            pem = authority_pem(secure, announce.get("ca"))
            handlers = [ProxyHandler({})]
            if pem:
                handlers.append(HTTPSHandler(context=ssl.create_default_context(cadata=pem)))
            yield origin, build_opener(*handlers), pem
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)


def mock_counts(opener, origin, namespace, *, websocket=False):
    """Allow the last request handler or WebSocket close to finish before taking the snapshot."""
    deadline = time.monotonic() + 5
    while True:
        with opener.open(origin + "/__admin/stats?namespace=" + namespace, timeout=2) as r:
            counts = json.load(r)
        if websocket:
            settled = counts["connections"]["closed"] == counts["connections"]["accepted"]
        else:
            settled = counts["completed"] == counts["received"]
        if settled:
            return counts
        if time.monotonic() >= deadline:
            raise RuntimeError("MOCK_TRUTH_UNSETTLED")
        time.sleep(0.05)
