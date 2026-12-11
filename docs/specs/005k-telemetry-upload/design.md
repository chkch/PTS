# S005-K 设计

独立 gRPC 进程只注册上传 RPC。沿用 Runner Gateway 的 mTLS 指纹映射，复用 Ingest 对 JSON/gzip、大小、作用域和同键内容的验证。解析和逻辑去重后，由 PostgreSQL 一次查询验证请求内的所有分片 attempt。授权完成后同步写入 ClickHouse，返回同一作用域内的批次键。

Runner 本地上传进程从 SQLite 队列读取并调用 gRPC，按 S005-E 验证 ACK 和删除。空队列按固定间隔检查。不可用、超时、暂时过载采用带抖动的有界指数退避。明确的请求或权限错误退出上传进程，队列保留供修复配置后恢复。

## 运行

先迁移 PostgreSQL、用 `TelemetryIngest.initialize()` 创建 ClickHouse 批次表，并配置 Runner 注册及证书映射。设置 `PTS_POSTGRES_DSN` 和 `PTS_CLICKHOUSE_DSN` 后启动。

```sh
uv run --locked python -m pts_platform.telemetry_gateway \
  --server-key ingest.key --server-chain ingest.pem \
  --runner-ca runner-ca.pem --certificate-nodes runner-nodes.json
```

Uploader 使用与现有 RunnerSpool 一致的 SQLite 文件。端点主机名须匹配遥测服务证书。

```sh
uv run --locked python -m pts_platform.telemetry_uploader \
  --spool runner.sqlite --endpoint ingest.example.internal:50052 \
  --gateway-ca ingest-ca.pem --runner-key runner.key --runner-chain runner.pem
```

重新生成 Python 遥测绑定。

```sh
uv run --locked python -m grpc_tools.protoc -I proto \
  --python_out=apps/platform/src --grpc_python_out=apps/platform/src \
  proto/pts_platform/runner_proto/telemetry.proto
```
