"""Finite loopback conformance from immutable snapshots and allocated rows.

The native scripts fetch a one-use batch from this process's memory. Request
values never enter script, CLI, environment, config, or engine output files.
"""

import hashlib
import re
import struct
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from pydantic import TypeAdapter

from pts_platform.datasets.allocation import RowReader
from pts_platform.http_spec.models import Snapshot, canonical, strict_json
from pts_platform.http_spec.runtime import RuntimeSigner, SecretResolver, prepare_request
from pts_platform.metrics import Recorder
from pts_platform.metrics.contract import Operation

from .compiler import validate_summary
from .process import run_process
from .smoke import SmokeResult, verify_engine
from .snapshot_metrics import METRIC_FILE, SnapshotTelemetry, collect_engine_metrics


class BatchError(ValueError):
    """Stable error code with no request or row values."""


@dataclass(frozen=True)
class PreparedBatch:
    snapshot_digest: str
    dataset_ref: object
    run_id: str
    row_indices: tuple[int, ...]
    requests: tuple[dict, ...] = field(repr=False)

    @property
    def count(self):
        return len(self.requests)


def fixture_wire_digest(item: dict) -> str:
    """Digest the fixture's selected wire fields, without retaining their values."""
    url = urlsplit(item["url"])
    uri = url.path + ("?" + url.query if url.query else "")
    headers = {name.lower(): value for name, value in item["headers"].items()}
    body = item["body"].encode() if item["body"] is not None else b""
    values = [item["method"].encode(), uri.encode()]
    for name in ("authorization", "content-type", "x-fixture-signature"):
        values.extend((name.encode(), headers.get(name, "").encode("latin-1")))
    values.append(body)
    digest = hashlib.sha256()
    for value in values:
        digest.update(struct.pack(">Q", len(value)))
        digest.update(value)
    return digest.hexdigest()


def prepare_batch(
    snapshot: Snapshot,
    reader: RowReader,
    count: int,
    *,
    secret_resolver: SecretResolver | None = None,
    signer: RuntimeSigner | None = None,
    expected_status: int = 200,
    expected_json_path: tuple[str | int, ...] = (),
    expected_json: str | None = None,
) -> PreparedBatch:
    """Render the whole finite batch before starting either native engine."""
    if snapshot.payload.spec.project_id != reader.dataset_ref.project_id:
        raise BatchError("PROJECT_MISMATCH")
    if type(count) is not int or not 1 <= count <= 20:
        raise BatchError("BATCH_SIZE_INVALID")
    config = snapshot.payload.config
    if (
        config.follow_redirects
        or config.retries != 0
        or config.tls_verify is not True
        or config.connect_timeout_ms != 3000
        or config.request_timeout_ms != 3000
        or snapshot.payload.spec.method not in {"GET", "POST"}
    ):
        raise BatchError("ENGINE_FEATURE_UNSUPPORTED")
    if type(expected_status) is not int or not 100 <= expected_status <= 599:
        raise BatchError("ASSERTION_INVALID")
    if (expected_json is None and expected_json_path) or any(
        type(part) not in {str, int} or isinstance(part, int) and part < 0
        for part in expected_json_path
    ):
        raise BatchError("ASSERTION_INVALID")
    try:
        expected = strict_json(expected_json) if expected_json is not None else None
    except (TypeError, ValueError, RecursionError):
        raise BatchError("ASSERTION_INVALID") from None
    requests = []
    indices = []
    for _ in range(count):
        row = reader.next_row()
        request = prepare_request(
            snapshot, {"data": row.as_variables()}, secret_resolver=secret_resolver, signer=signer
        )
        url = urlsplit(request.url)
        try:
            port = url.port
        except ValueError:
            raise BatchError("ENGINE_TARGET_UNSUPPORTED") from None
        if (
            url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or not port
            or port < 1024
            or port == 50002
            or url.username
            or url.password
            or url.fragment
            or not re.fullmatch(r"/v1/(?:echo|fail|verify(?:/[^/?#]*)?)", url.path)
            or len(parse_qs(url.query).get("namespace", [])) != 1
        ):
            raise BatchError("ENGINE_TARGET_UNSUPPORTED")
        if request.body is not None and len(request.body) > 4096:
            raise BatchError("ENGINE_BODY_TOO_LARGE")
        headers = dict(request.headers)
        if any(
            name in headers
            for name in (
                "host",
                "content-length",
                "transfer-encoding",
                "connection",
                "content-encoding",
            )
        ):
            raise BatchError("ENGINE_HEADER_UNSUPPORTED")
        try:
            for name, value in headers.items():
                name.encode("ascii")
                value.encode("latin-1")
        except UnicodeError:
            raise BatchError("ENGINE_HEADER_UNSUPPORTED") from None
        requests.append(
            {
                "method": request.method,
                "url": request.url,
                "headers": headers,
                "body": request.body.decode() if request.body is not None else None,
                "status": expected_status,
                "json_path": expected_json_path,
                "json_expected": expected,
                "check_json": expected_json is not None,
            }
        )
        indices.append(row.row_index)
    return PreparedBatch(
        snapshot.digest, reader.dataset_ref, reader.run_id, tuple(indices), tuple(requests)
    )


K6_SCRIPT = """import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';
const telemetry = __K6_TELEMETRY__;
const started = new Counter('pts_http_start');
const completed = new Trend('pts_http_complete');
const requests = new Counter('pts_requests');
const failed = new Counter('pts_failed');
export const options = {scenarios:{batch:{executor:'shared-iterations',vus:1,
  iterations:__COUNT__,maxDuration:'30s'}},maxRedirects:0,
  ...(telemetry ? {systemTags:[]} : {})};
function equal(a,b) {
  if (typeof a!==typeof b || a===null || b===null) return a===b;
  if (typeof a!=='object') return a===b;
  if (Array.isArray(a)!==Array.isArray(b)) return false;
  const ak=Object.keys(a).sort(), bk=Object.keys(b).sort();
  return ak.length===bk.length && ak.every((k,i)=>k===bk[i]&&equal(a[k],b[k]));
}
export function setup() {
  const response=http.get('__CONFIG_URL__',{timeout:'3s'});
  if (response.status!==200) throw Error('BATCH_UNAVAILABLE');
  return response.json();
}
export default function(data) {
  const item=data.requests[__ITER];
  if (telemetry) started.add(1);
  const response=http.request(item.method,item.url,item.body,
    {headers:item.headers,redirects:0,timeout:'3s'});
  let ok=response.status===item.status;
  if (ok && item.check_json) {
    try {
      let value=response.json();
      for (const part of item.json_path) {
        if (value===null || !Object.prototype.hasOwnProperty.call(value,part)) {
          throw Error('MISSING_PATH');
        }
        value=value[part];
      }
      ok=equal(value,item.json_expected);
    } catch (_) { ok=false; }
  }
  if (telemetry) {
    const outcome = response.error_code === 1050 ? 'timeout' : (ok ? 'success' : 'failed');
    completed.add(Math.round(response.timings.duration * 1000), {outcome});
  }
  requests.add(1); failed.add(ok?0:1);
}
export function handleSummary(data) {
  return {'result.json':JSON.stringify({engine:'k6',
    requests:data.metrics.pts_requests?.values?.count ?? null,
    failed:data.metrics.pts_failed?.values?.count ?? null})};
}
"""

LOCUST_SCRIPT = """import json
from datetime import UTC, datetime
from urllib.request import build_opener, ProxyHandler
from locust import HttpUser, task, constant, events
from requests.exceptions import Timeout
TELEMETRY = __LOCUST_TELEMETRY__
with build_opener(ProxyHandler({})).open('__CONFIG_URL__',timeout=3) as source:
    ITEMS=json.load(source)['requests']

def sample(metric, value, outcome=None):
    tags = {'outcome': outcome} if outcome is not None else {}
    data = {'time': datetime.now(UTC).isoformat(), 'value': value, 'tags': tags}
    with open('__METRIC_FILE__', 'a') as output:
        output.write(json.dumps({'type': 'Point', 'metric': metric, 'data': data}) + '\\n')

def equal(a,b):
    if (type(a) in (int,float) and type(b) in (int,float)):
        return a==b
    if type(a) is not type(b): return False
    if isinstance(a,dict):
        return a.keys()==b.keys() and all(equal(a[k],b[k]) for k in a)
    if isinstance(a,list):
        return len(a)==len(b) and all(equal(x,y) for x,y in zip(a,b))
    return a==b

@events.quitting.add_listener
def result(environment, **kwargs):
    stats=environment.stats.total
    with open('result.json','w') as output:
        json.dump({'engine':'locust','requests':stats.num_requests,
                   'failed':stats.num_failures},output)
    environment.process_exit_code=1 if stats.num_failures else 0

class BatchUser(HttpUser):
    host='http://127.0.0.1'
    wait_time=constant(0)
    def on_start(self): self.sent=0
    @task
    def send(self):
        item=ITEMS[self.sent]
        if TELEMETRY:
            sample('pts_http_start', 1)
        with self.client.request(item['method'],item['url'],data=item['body'],
            headers=item['headers'],allow_redirects=False,timeout=3,
            catch_response=True,name='batch') as response:
            ok=response.status_code==item['status']
            if ok and item['check_json']:
                try:
                    value=response.json()
                    for part in item['json_path']:
                        value=value[part]
                    ok=equal(value,item['json_expected'])
                except (ValueError,KeyError,IndexError,TypeError): ok=False
            if TELEMETRY:
                timed_out = isinstance(getattr(response, 'error', None), Timeout)
                outcome = 'timeout' if timed_out else ('success' if ok else 'failed')
                sample('pts_http_complete', round(response.request_meta['response_time'] * 1000),
                       outcome)
            if not ok: response.failure('ASSERTION_FAILED')
        self.sent+=1
        if self.sent>=len(ITEMS): self.environment.runner.quit()
"""


def run_batch(
    batch: PreparedBatch,
    engine: str,
    executable,
    workdir,
    timeout_seconds=10,
    cancel_event=None,
    *,
    telemetry: SnapshotTelemetry | None = None,
) -> SmokeResult:
    if engine not in {"k6", "locust"}:
        raise BatchError("ENGINE_UNSUPPORTED")
    workdir = Path(workdir).resolve()
    if workdir.exists():
        raise BatchError("RUN_DIRECTORY_EXISTS")
    executable = Path(executable).resolve()
    verify_engine(engine, executable)
    payload = canonical({"requests": batch.requests}).encode()
    if len(payload) > 256 * 1024:
        raise BatchError("BATCH_TOO_LARGE")
    recorder = None
    if telemetry is not None:
        TypeAdapter(Operation).validate_python(telemetry.operation)
        recorder = Recorder(
            project_id=batch.dataset_ref.project_id,
            run_id=batch.run_id,
            workload_id=telemetry.workload_id,
            shard_id=telemetry.shard_id,
            attempt=telemetry.attempt,
            slo_thresholds_us=telemetry.slo_thresholds_us,
        )
    served = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/batch" or served.is_set() or self.client_address[0] != "127.0.0.1":
                self.send_error(404)
                return
            served.set()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/batch"
        workdir.mkdir(mode=0o700)
        source = (
            (K6_SCRIPT if engine == "k6" else LOCUST_SCRIPT)
            .replace("__CONFIG_URL__", endpoint)
            .replace("__COUNT__", str(batch.count))
            .replace("__K6_TELEMETRY__", "true" if telemetry else "false")
            .replace("__LOCUST_TELEMETRY__", "True" if telemetry else "False")
            .replace("__METRIC_FILE__", METRIC_FILE)
        )
        filename = "script.js" if engine == "k6" else "locustfile.py"
        script = workdir / filename
        script.write_text(source)
        script.chmod(0o600)
        (workdir / "manifest.json").write_text(
            canonical(
                {
                    "snapshot_digest": batch.snapshot_digest,
                    "dataset_ref": batch.dataset_ref.model_dump(mode="json"),
                    "run_id": batch.run_id,
                    "row_indices": batch.row_indices,
                    "engine": engine,
                    "count": batch.count,
                }
            )
        )
        if engine == "k6":
            (workdir / "k6-config.json").write_text("{}")
            command = (
                str(executable),
                "run",
                "--quiet",
                "--no-color",
                "--config",
                "k6-config.json",
                *(("--out", f"json={METRIC_FILE}") if telemetry is not None else ()),
                filename,
            )
        else:
            (workdir / "locust.conf").write_text("")
            command = (
                str(executable),
                "-f",
                filename,
                "--config",
                "locust.conf",
                "--headless",
                "-u",
                "1",
                "-r",
                "1",
                "--run-time",
                "30s",
                "--stop-timeout",
                "1",
                "--only-summary",
                "--exit-code-on-error",
                "1",
                "--loglevel",
                "WARNING",
                "--logfile",
                "/dev/null",
            )
        outcome = run_process(command, workdir, timeout_seconds, cancel_event, discard_output=True)
        result = _snapshot_result(engine, batch.count, workdir, outcome)
        if telemetry is not None and recorder is not None:
            telemetry.spool.enqueue(
                collect_engine_metrics(
                    workdir / METRIC_FILE,
                    recorder,
                    telemetry.operation,
                    expected_count=batch.count,
                    expected_failures=result.failed if result.requests == batch.count else None,
                )
            )
        return result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _snapshot_result(engine, count, workdir, outcome):
    if outcome.status != "EXITED":
        status = outcome.status if outcome.status in {"TIMED_OUT", "CANCELED"} else "FAILED"
        return SmokeResult(
            engine,
            status,
            outcome.returncode,
            None,
            None,
            outcome.status,
            outcome.duration_seconds,
        )
    summary = workdir / "result.json"
    if not summary.is_file():
        values = dict(status="FAILED", error_code="SUMMARY_MISSING", requests=None, failed=None)
    elif summary.stat().st_size > 65536:
        values = dict(status="FAILED", error_code="METRICS_INCOMPLETE", requests=None, failed=None)
    else:
        try:
            values = validate_summary(summary.read_text(), engine, count, outcome.returncode)
        except UnicodeError:
            values = dict(
                status="FAILED", error_code="METRICS_INCOMPLETE", requests=None, failed=None
            )
    return SmokeResult(
        engine=engine,
        exit_code=outcome.returncode,
        duration_seconds=outcome.duration_seconds,
        **values,
    )
