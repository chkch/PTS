#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
context=$(mktemp -d)
name="pts-host-simulation-$(printf '%s' "${context##*.}" | tr '[:upper:]' '[:lower:]')"
image="$name:local"
network=""
database=""

cleanup() {
    if [ -n "$database" ]; then docker stop "$database" >/dev/null || :; fi
    if [ -n "$network" ]; then docker network rm "$network" >/dev/null || :; fi
    if docker image inspect "$image" >/dev/null 2>&1; then
        docker image rm "$image" >/dev/null || :
    fi
    python3 -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$context"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

go_tool=${PTS_TEST_GO:-go}
"$go_tool" version
docker image inspect python:3.12-alpine >/dev/null 2>&1 || docker pull python:3.12-alpine

uv build --wheel --out-dir "$context"
uv export --locked --no-dev --no-emit-project --no-hashes --no-annotate --quiet \
    > "$context/platform-requirements.txt"
grep -E '^(annotated-types|grpcio|protobuf|psycopg|psycopg-binary|pydantic|pydantic-core|typing-extensions|typing-inspection)==' \
    "$context/platform-requirements.txt" > "$context/requirements.txt"
docker build --secret id=pts_ca,src=/etc/ssl/certs/ca-certificates.crt \
    -t "$image" -f - "$context" <<'DOCKERFILE'
FROM python:3.12-alpine
RUN --mount=type=bind,source=.,target=/build --mount=type=secret,id=pts_ca \
    PIP_CERT=/run/secrets/pts_ca python -m pip install --no-cache-dir --no-deps \
    --only-binary=:all: -r /build/requirements.txt /build/*.whl
DOCKERFILE

docker network create "$name" >/dev/null
network="$name"
database=$(docker run --rm -d --network "$network" --network-alias postgres \
    -p 127.0.0.1::5432 -e POSTGRES_PASSWORD=pts_test -e POSTGRES_DB=pts_test postgres:17.12-alpine)
remaining=30
until docker exec "$database" pg_isready -h 127.0.0.1 -U postgres -d pts_test >/dev/null; do
    remaining=$((remaining - 1))
    if [ "$remaining" -eq 0 ]; then
        docker logs "$database" >&2
        exit 1
    fi
    sleep 1
done
address=$(docker port "$database" 5432/tcp)
if [ "$#" -eq 0 ]; then
    set -- 'tests/integration/test_postgres_leases.py::test_native_routed_container_partition[isolated-hosts]'
fi
CGO_ENABLED=0 PTS_TEST_GO="$go_tool" PTS_TEST_CONTAINER_IMAGE="$image" PTS_TEST_CONTAINER_NETWORK="$network" \
    PTS_TEST_CONTAINER_DATABASE=postgres \
    PTS_TEST_POSTGRES_DSN="postgresql://postgres:pts_test@$address/pts_test" \
    uv run --locked pytest -qs "$@"
