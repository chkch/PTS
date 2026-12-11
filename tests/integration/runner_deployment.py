"""Subprocess fixtures for the Linux PostgreSQL deployment regression."""

import json
import os
import select
import socket
import socketserver
import subprocess
from contextlib import contextmanager, suppress
from threading import Event, Thread
from time import monotonic, sleep

import grpc
import pytest
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto.runner_pb2 import RegisterRequest
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from runner_tls import certificates


class Deployment:
    def __init__(self, go, source, work, store):
        self.work = work
        self.store = store
        subprocess.run(
            [go, "build", "-o", f"{work}/", "./cmd/lease-supervisor", "./cmd/runner-issue"],
            cwd=source,
            check=True,
            timeout=120,
        )
        subprocess.run(
            [go, "test", "-c", "-o", str(work / "runner.test"), "."],
            cwd=source,
            check=True,
            timeout=120,
        )
        self.ca, self.gateway_ca, pairs = certificates(work)
        self.server_key, self.server_chain = pairs["server"]
        issuance = json.loads(
            subprocess.check_output(
                [
                    work / "runner-issue",
                    "--ca-cert",
                    "runner-ca.pem",
                    "--ca-key",
                    "runner-ca.key",
                    "--csr",
                    "n1.csr",
                    "--node",
                    "n1",
                    "--valid-days",
                    "1",
                ],
                cwd=work,
                timeout=10,
            )
        )
        (work / "issued.pem").write_text(issuance["certificate_pem"], encoding="ascii")
        self.nodes = issuance["certificate_nodes"]
        self.port = 0

    @contextmanager
    def gateway(self):
        server, bound_port = create_server(
            self.store,
            f"127.0.0.1:{self.port}",
            server_key=self.server_key,
            server_chain=self.server_chain,
            runner_ca=self.ca,
            certificate_nodes=self.nodes,
        )
        self.port = bound_port
        server.start()
        try:
            yield
        finally:
            server.stop(0).wait(timeout=3)

    def probe(self, port, *, timeout):
        credentials = grpc.ssl_channel_credentials(
            self.gateway_ca,
            (self.work / "n1.key").read_bytes(),
            (self.work / "issued.pem").read_bytes(),
        )
        with grpc.secure_channel(f"localhost:{port}", credentials) as channel:
            return RunnerGatewayStub(channel).Register(
                RegisterRequest(node_id="n1", node_name="n1", agent_version="test"),
                timeout=timeout,
            )

    @contextmanager
    def runner(self, name, lease=None, *, port=None):
        config, log, pids = (self.work / f"{name}.{suffix}" for suffix in ("json", "log", "pids"))
        config.write_text(
            json.dumps(
                {
                    "Target": f"127.0.0.1:{self.port if port is None else port}",
                    "ServerCA": str(self.work / "gateway-ca.pem"),
                    "Certificate": str(self.work / "issued.pem"),
                    "Key": str(self.work / "n1.key"),
                    "Root": str(self.work / name),
                    "Supervisor": str(self.work / "lease-supervisor"),
                    "PIDs": str(pids),
                    **(
                        {
                            "Token": lease.fencing_token,
                            "Revision": lease.revision,
                            "Deadline": lease.expires_at.isoformat(),
                        }
                        if lease
                        else {}
                    ),
                }
            ),
            encoding="utf-8",
        )
        with (
            log.open("wb") as output,
            subprocess.Popen(
                [self.work / "runner.test", "-test.run=^TestDeploymentRunnerProcess$"],
                env={**os.environ, "PTS_TEST_DEPLOYMENT_RUNNER": str(config)},
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
                text=True,
            ) as runner,
        ):
            try:
                yield runner, log, pids
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=3)


@contextmanager
def kernel_control_drop(port):
    """Drop both TCP directions for one IPv4 loopback Gateway port."""
    command = ["iptables"] if os.geteuid() == 0 else ["sudo", "-n", "iptables"]
    rule = [
        "OUTPUT",
        "-o",
        "lo",
        "-s",
        "127.0.0.1/32",
        "-d",
        "127.0.0.1/32",
        "-p",
        "tcp",
        "-m",
        "multiport",
        "--ports",
        str(port),
        "-j",
        "DROP",
    ]
    subprocess.run([*command, "-w", "5", "-I", *rule], check=True, timeout=10)
    try:
        yield
    finally:
        subprocess.run([*command, "-w", "5", "-D", *rule], check=True, timeout=10)


@contextmanager
def control_proxy(gateway_port):
    """Discard both directions without closing established TCP connections."""
    dropping = Event()
    stopping = Event()

    @contextmanager
    def drop():
        dropping.set()
        try:
            yield
        finally:
            dropping.clear()

    class Forward(socketserver.BaseRequestHandler):
        def handle(self):
            with (
                suppress(OSError),
                socket.create_connection(("127.0.0.1", gateway_port), timeout=1) as gateway,
            ):
                self.request.settimeout(1)
                peers = {self.request: gateway, gateway: self.request}
                while not stopping.is_set():
                    readable, _, _ = select.select(list(peers), [], [], 0.05)
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        if not dropping.is_set():
                            peers[source].sendall(data)

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Forward) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            yield server.server_address[1], drop
        finally:
            stopping.set()
            server.shutdown()
            worker.join()


def eventually(description, predicate, *, timeout=5):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if value := predicate():
            return value
        sleep(0.02)
    pytest.fail(description)


def process_active(pid):
    result = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and not result.stdout.strip().startswith("Z")


def active_workload(pids):
    if not pids.exists():
        return None
    values = [int(pid) for pid in pids.read_text(encoding="ascii").split()]
    if len(values) == 2 and all(process_active(pid) for pid in values):
        return [*values, os.getpgid(values[0])]
    return None
