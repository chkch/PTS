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
            node, attempt, token = self.path.removeprefix("/").split("/")
            print(json.dumps([node, int(attempt), int(token), time()]), flush=True)
        self.send_response(204)
        self.end_headers()

    def log_request(self, *_):
        pass


def workload(host, node, attempt, token):
    while True:
        connection = HTTPConnection(host, timeout=0.3)
        try:
            connection.request("GET", f"/{node}/{attempt}/{token}")
            connection.getresponse().read()
        except OSError:
            pass  # The target may still be starting.
        finally:
            connection.close()
        sleep(0.05)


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
    else:
        raise ValueError(f"unknown topology fixture: {mode}")
