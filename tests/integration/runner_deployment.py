"""Subprocess fixtures for the Linux PostgreSQL deployment regression."""

import json
import os
import select
import shutil
import socket
import socketserver
import subprocess
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import grpc
import pytest
from psycopg.conninfo import make_conninfo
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
    def runner(self, name, lease=None, *, port=None, target=None, container=None, work=None):
        work = work or self.work
        config, log, pids = (work / f"{name}.{suffix}" for suffix in ("json", "log", "pids"))
        runtime = Path("/runner") if container else work
        config.write_text(
            json.dumps(
                {
                    "Target": target or f"127.0.0.1:{self.port if port is None else port}",
                    "ServerCA": str(runtime / "gateway-ca.pem"),
                    "Certificate": str(runtime / "issued.pem"),
                    "Key": str(runtime / "n1.key"),
                    "Root": str(runtime / name),
                    "Supervisor": str(runtime / "lease-supervisor"),
                    "PIDs": str(runtime / pids.name),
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
        command = [runtime / "runner.test", "-test.run=^TestDeploymentRunnerProcess$"]
        key = "PTS_TEST_DEPLOYMENT_RUNNER"
        if container:
            remote_config = runtime / config.name
            docker("cp", config, f"{container}:{remote_config}")
            command = ["docker", "exec", "-i", "-e", f"{key}={remote_config}", container, *command]
        with (
            log.open("wb") as output,
            subprocess.Popen(
                command,
                env={**os.environ, key: str(config)},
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


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], text=True, timeout=30, env=env).strip()


@contextmanager
def deployment_container(*args, files, env=None):
    container = docker("create", *args, env=env)
    try:
        docker("cp", files, f"{container}:/")
        docker("start", container)
        try:
            yield container
        finally:
            docker("stop", "--time", "2", container)
    finally:
        docker("container", "rm", container)


class ContainerDeployment(Deployment):
    def __init__(self, go, source, work, store, *, image, network, database, dsn):
        super().__init__(go, source, work, store)
        self.image = image
        self.network = network
        self.dsn = make_conninfo(dsn, host=database, port=5432)
        self.gateway_work = work / "gateway"
        self.runner_work = work / "runner"
        self.gateway_work.mkdir(mode=0o700)
        self.runner_work.mkdir(mode=0o700)
        for name in ("server.key", "server.pem", "runner-ca.pem"):
            shutil.copy2(work / name, self.gateway_work)
        (self.gateway_work / "nodes.json").write_text(json.dumps(self.nodes), encoding="utf-8")
        for name in ("runner.test", "lease-supervisor", "gateway-ca.pem", "issued.pem", "n1.key"):
            shutil.copy2(work / name, self.runner_work)

    @contextmanager
    def gateway(self):
        with deployment_container(
            "--network",
            self.network,
            "--network-alias",
            "gateway",
            "-e",
            "PTS_POSTGRES_DSN",
            self.image,
            "python",
            "-m",
            "pts_platform.runner_gateway",
            "--listen",
            "0.0.0.0:50051",
            "--server-key",
            "/gateway/server.key",
            "--server-chain",
            "/gateway/server.pem",
            "--runner-ca",
            "/gateway/runner-ca.pem",
            "--certificate-nodes",
            "/gateway/nodes.json",
            files=self.gateway_work,
            env={**os.environ, "PTS_POSTGRES_DSN": self.dsn},
        ) as gateway:
            yield gateway

    @staticmethod
    def wait_gateway(runner):
        probe = """
from pathlib import Path

import grpc
from pts_platform.runner_proto.runner_pb2 import RegisterRequest
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub

root = Path("/runner")
credentials = grpc.ssl_channel_credentials(
    (root / "gateway-ca.pem").read_bytes(),
    (root / "n1.key").read_bytes(),
    (root / "issued.pem").read_bytes(),
)
options = (("grpc.ssl_target_name_override", "localhost"),)
with grpc.secure_channel("gateway:50051", credentials, options) as channel:
    try:
        result = RunnerGatewayStub(channel).Register(
            RegisterRequest(node_id="n1", node_name="n1", agent_version="test"),
            timeout=0.5,
        )
        print(result.runner_id)
    except grpc.RpcError as error:
        print(error.code().name)
"""

        def registered():
            return docker("exec", runner, "python", "-c", probe) == "n1"

        eventually("Container Gateway did not accept authenticated registrations", registered)

    @contextmanager
    def runner_container(self):
        with deployment_container(
            "--init",
            "-e",
            "NO_PROXY=gateway,localhost,127.0.0.1",
            "-e",
            "no_grpc_proxy=gateway",
            "--network",
            self.network,
            self.image,
            "sleep",
            "infinity",
            files=self.runner_work,
        ) as runner:
            yield runner

    @contextmanager
    def partition(self, runner):
        docker("network", "disconnect", self.network, runner)
        try:
            yield
        finally:
            docker("network", "connect", self.network, runner)

    @staticmethod
    def workload_pids(container, pids):
        output = docker(
            "exec",
            container,
            "sh",
            "-c",
            'if [ -s "$1" ]; then cat "$1"; fi',
            "pids",
            f"/runner/{pids.name}",
        )
        return [int(pid) for pid in output.split()]

    @staticmethod
    def active(container, pid):
        return docker(
            "exec",
            container,
            "python",
            "-c",
            "from pathlib import Path\n"
            "from contextlib import suppress\n"
            "import sys\n"
            "with suppress(FileNotFoundError, ProcessLookupError):\n"
            "    p = Path('/proc') / sys.argv[1] / 'stat'\n"
            "    print(p.read_text().rsplit(')', 1)[1].split()[0])",
            str(pid),
        ) not in {"", "Z"}
