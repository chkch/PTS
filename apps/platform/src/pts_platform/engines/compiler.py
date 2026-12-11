"""Native finite scripts; configuration is data, never interpolated executable code."""

import json
from dataclasses import dataclass

from pts_platform.http_spec.models import strict_json

from .models import SmokeSpec


@dataclass(frozen=True)
class CompiledScript:
    filename: str
    source: str


def capabilities(engine):
    if engine not in {"k6", "locust"}:
        raise ValueError("ENGINE_CAPABILITY_UNSUPPORTED")
    return dict(
        protocols=("http",),
        load_units=("finite_iterations",),
        runtime_controls=("stop",),
        distributed_modes=(),
        max_certified_capacity=None,
        metrics_schema_version="engine-native-summary/v1",
    )


def compile_smoke(spec: SmokeSpec, controls=()) -> CompiledScript:
    if any(control not in capabilities(spec.engine)["runtime_controls"] for control in controls):
        raise ValueError("ENGINE_CAPABILITY_UNSUPPORTED")
    config = json.dumps(spec.model_dump(mode="json"), ensure_ascii=True)
    if spec.engine == "k6":
        source = (
            """import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';
const CONFIG = """
            + config
            + """;
const failed = new Counter('pts_failed');
export const options = {
  scenarios: {smoke: {executor:'shared-iterations', vus:1,
    iterations:CONFIG.iterations, maxDuration:'30s'}},
  thresholds: {checks:['rate==1']},
  maxRedirects:0,
};
export default function () {
  const response=http.request(CONFIG.method,CONFIG.url,CONFIG.body_json,{
    redirects:0,timeout:'3s',headers:{'Content-Type':'application/json'}});
  const ok=check(response,{'status is 200':r=>r.status===200});
  failed.add(ok?0:1);
  sleep(CONFIG.interval_ms/1000);
}
export function handleSummary(data) {
  return {'result.json':JSON.stringify({engine:'k6',
    requests:data.metrics.http_reqs?.values?.count ?? null,
    failed:data.metrics.pts_failed?.values?.count ?? null})};
}
"""
        )
        return CompiledScript("script.js", source)
    source = (
        """import json
from urllib.parse import urlsplit
from locust import HttpUser, task, constant, events
CONFIG=json.loads("""
        + repr(config)
        + """)

@events.quitting.add_listener
def result(environment, **kwargs):
    stats=environment.stats.total
    with open('result.json','w') as output:
        json.dump({'engine':'locust','requests':stats.num_requests,'failed':stats.num_failures},output)
    environment.process_exit_code=1 if stats.num_failures else 0

class SmokeUser(HttpUser):
    host=urlsplit(CONFIG['url']).scheme+'://'+urlsplit(CONFIG['url']).netloc
    wait_time=constant(CONFIG['interval_ms']/1000)
    def on_start(self):
        self.sent=0
    @task
    def smoke(self):
        with self.client.request(CONFIG['method'],CONFIG['url'],data=CONFIG['body_json'],
            headers={'Content-Type':'application/json'},allow_redirects=False,
            timeout=3,catch_response=True,name='smoke') as response:
            if response.status_code!=200:
                response.failure('HTTP_STATUS')
        self.sent+=1
        if self.sent>=CONFIG['iterations']:
            self.environment.runner.quit()
"""
    )
    return CompiledScript("locustfile.py", source)


def validate_summary(content, engine, expected, exit_code):
    try:
        data = strict_json(content)
        valid = (
            isinstance(data, dict)
            and set(data) == {"engine", "requests", "failed"}
            and data["engine"] == engine
            and type(data["requests"]) is int
            and type(data["failed"]) is int
            and data["requests"] == expected
            and 0 <= data["failed"] <= data["requests"]
        )
    except (ValueError, TypeError, RecursionError):
        valid = False
    if not valid:
        return dict(status="FAILED", error_code="METRICS_INCOMPLETE", requests=None, failed=None)
    status = "COMPLETED" if data["failed"] == 0 and exit_code == 0 else "FAILED"
    error = (
        None
        if status == "COMPLETED"
        else ("HTTP_FAILURE" if data["failed"] else "ENGINE_EXIT_ERROR")
    )
    return dict(status=status, error_code=error, requests=data["requests"], failed=data["failed"])
