"""Private TCP relay and HTTP traffic fixture for Runner deployment tests."""

import json
import select
import socket
import socketserver
import sys
from contextlib import suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import sleep, time
from urllib.parse import quote, unquote


def control_relay(bind, upstream, dropping, stopping=lambda: False):
    class Forward(socketserver.BaseRequestHandler):
        def handle(self):
            with suppress(OSError), socket.create_connection(upstream, timeout=1) as gateway:
                self.request.settimeout(1)
                peers = {self.request: gateway, gateway: self.request}
                while not stopping():
                    readable, _, _ = select.select(list(peers), [], [], 0.05)
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        if not dropping():
                            peers[source].sendall(data)

    return socketserver.ThreadingTCPServer(bind, Forward)


class Target(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            node, attempt, token, shard = self.path.removeprefix("/").split("/")
            print(json.dumps([node, int(attempt), int(token), unquote(shard), time()]), flush=True)
        self.send_response(204)
        self.end_headers()

    def log_request(self, *_):
        pass


def workload(host, node, attempt, token, shard):
    path = f"/{node}/{attempt}/{token}/{quote(shard, safe='')}"
    while True:
        connection = HTTPConnection(host, timeout=0.3)
        try:
            connection.request("GET", path)
            connection.getresponse().read()
        except OSError:
            pass  # The target may still be starting.
        finally:
            connection.close()
        sleep(0.05)


def observe_stop(runner, deadline, *workload_pids):
    def state(pid):
        with suppress(FileNotFoundError, ProcessLookupError):
            stat = Path(f"/proc/{pid}/stat").read_text()
            return stat.rsplit(")", 1)[1].split()[0]
        return None

    deadline = float(deadline)
    while time() <= deadline + 0.5:
        states = [state(pid) for pid in workload_pids]
        assert state(runner) == "T", "Go Runner is no longer paused"
        if all(status in {None, "Z"} for status in states):
            print(time())
            return
        sleep(0.005)
    raise AssertionError("Workload was still running at the hard TTL observation limit")


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "relay":
        with control_relay(
            ("0.0.0.0", 50051), ("gateway", 50051), Path("/tmp/drop-control").exists
        ) as server:
            server.serve_forever()
    elif mode == "target":
        with HTTPServer(("0.0.0.0", 8080), Target) as server:
            server.serve_forever()
    elif mode == "workload":
        workload(*args)
    elif mode == "observe-stop":
        observe_stop(*args)
    else:
        raise ValueError(f"unknown topology fixture: {mode}")
