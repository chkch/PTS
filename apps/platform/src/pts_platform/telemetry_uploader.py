"""Drain a Runner's SQLite telemetry queue over the authenticated ingest channel."""

import argparse
import logging
import math
import random
import signal
from pathlib import Path
from threading import Event

import grpc

from pts_platform.runner_spool import RunnerSpool, Upload
from pts_platform.telemetry_gateway import TelemetryUpload

_RETRYABLE = {
    grpc.StatusCode.UNAVAILABLE,
    grpc.StatusCode.DEADLINE_EXCEEDED,
    grpc.StatusCode.RESOURCE_EXHAUSTED,
}
logger = logging.getLogger(__name__)


def run_uploads(
    spool: RunnerSpool,
    upload: Upload,
    stop: Event,
    *,
    interval: float = 1.0,
    max_backoff: float = 30.0,
) -> None:
    if not (math.isfinite(max_backoff) and 0 < interval <= max_backoff):
        raise ValueError("Expected 0 < interval <= finite max_backoff")
    delay = interval
    while not stop.is_set():
        try:
            ack = spool.upload_once(upload)
        except grpc.RpcError as error:
            if error.code() not in _RETRYABLE:
                raise
            logger.warning("Telemetry upload deferred (%s)", error.code().name)
            stop.wait(random.uniform(delay / 2, delay))
            delay = min(delay * 2, max_backoff)
        else:
            delay = interval
            if not ack:
                stop.wait(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--gateway-ca", type=Path, required=True)
    parser.add_argument("--runner-key", type=Path, required=True)
    parser.add_argument("--runner-chain", type=Path, required=True)
    parser.add_argument("--server-name", help="Operator-owned expected TLS server name")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    credentials = grpc.ssl_channel_credentials(
        args.gateway_ca.read_bytes(), args.runner_key.read_bytes(), args.runner_chain.read_bytes()
    )
    options = (("grpc.ssl_target_name_override", args.server_name),) if args.server_name else ()
    with grpc.secure_channel(args.endpoint, credentials, options=options) as channel:
        try:
            run_uploads(RunnerSpool(args.spool), TelemetryUpload(channel), Event())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
