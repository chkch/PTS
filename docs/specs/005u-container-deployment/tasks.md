# S005-U 执行与验证

在 Linux 上使用 Docker、OpenSSL、uv 和仓库 `.go-version` 指定的 Go。以下命令从仓库根目录执行。测试使用专用网络和临时 PostgreSQL。mTLS 注册探测从 Runner 容器发出。Gateway 仅通过私有网络访问。

```sh
set -eu
pts_context=$(mktemp -d)
pts_network=""
pts_database=""
cleanup() {
  if [ -n "$pts_database" ]; then docker stop "$pts_database"; fi
  if [ -n "$pts_network" ]; then docker network rm "$pts_network"; fi
  python3 -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$pts_context"
}
trap cleanup EXIT
pts_network=$(docker network create "pts-s005u-$$")

uv build --wheel --out-dir "$pts_context"
uv export --locked --no-dev --no-emit-project --format requirements-txt \
  --output-file "$pts_context/requirements.txt"
docker build --secret id=pts_ca,src=/etc/ssl/certs/ca-certificates.crt \
  -t pts-s005u:local -f - "$pts_context" <<'DOCKERFILE'
FROM python:3.12-slim-bookworm
COPY *.whl requirements.txt /tmp/
RUN --mount=type=secret,id=pts_ca PIP_CERT=/run/secrets/pts_ca \
    python -m pip install --no-cache-dir -r /tmp/requirements.txt && \
    python -m pip install --no-cache-dir --no-deps /tmp/*.whl
DOCKERFILE

pts_database=$(docker run --rm -d --network "$pts_network" --network-alias postgres \
  -p 127.0.0.1::5432 -e POSTGRES_PASSWORD=pts_test -e POSTGRES_DB=pts_test postgres:17.12)
for pts_try in $(seq 1 30); do
  if docker exec "$pts_database" pg_isready -h 127.0.0.1 -U postgres -d pts_test; then
    break
  fi
  sleep 1
done
docker exec "$pts_database" pg_isready -h 127.0.0.1 -U postgres -d pts_test
pts_address=$(docker port "$pts_database" 5432/tcp)
PTS_TEST_CONTAINER_IMAGE=pts-s005u:local PTS_TEST_CONTAINER_NETWORK="$pts_network" \
  PTS_TEST_CONTAINER_DATABASE=postgres \
  PTS_TEST_POSTGRES_DSN="postgresql://postgres:pts_test@${pts_address}/pts_test" \
  PTS_TEST_GO=go uv run --locked pytest -qs \
  tests/integration/test_postgres_leases.py::test_native_container_deployment
```

## 结果

- 测试入口在部署实现缺失时先失败。随后实测识别了容器代理对内部 gRPC 的影响，并把注册探测移到私有网络内，避开 rootless Docker 的宿主机端口冲突。
- Linux AMD64、rootless Docker 29.9.2、PostgreSQL 17.12、Go 1.27.5。正常停流和账本确认用时 0.173 秒，Gateway 重启后通过 mTLS 注册探测。
- Runner 断开私有网络后，Gateway 的控制端口仍可连接。负载和子进程在 8 秒租约截止后 11 毫秒完成停流。网络恢复前旧租约仍占用分片。恢复后对账只关闭一次，替代 attempt 的 fencing token 递增。
- 本地 Python 全量回归通过 437 项，12 项 ClickHouse 相关测试跳过。Ruff 和 Python 构建通过。
