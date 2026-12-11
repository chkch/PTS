# S005-V 执行与验证

使用 Linux Docker、OpenSSL、uv 和仓库指定的 Go。沿用 [S005-U 的构建和临时数据库流程](../005u-container-deployment/tasks.md)。先拉取 `python:3.12-alpine`，供转发和 HTTP 目标容器使用。根目录执行 S005-U 流程的最后一条测试命令时，将 pytest 节点换成 `tests/integration/test_postgres_leases.py::test_native_routed_container_partition`。运行整个文件可同时验证 S005-U 和 Go/Python/PostgreSQL 回归。

默认使用 S005-U 的平台镜像。使用 vfs 且磁盘有限时，数据库可用 `postgres:17.12-alpine`，平台镜像可从同一锁文件导出 Gateway 的运行依赖。将下列命令替换 S005-U 的依赖导出步骤，并在 Dockerfile 第一次 pip 安装时加 `--no-deps`。

```sh
uv export --locked --no-dev --no-emit-project --no-hashes --no-annotate --quiet \
  | rg '^(annotated-types|grpcio|protobuf|psycopg|psycopg-binary|pydantic|pydantic-core|typing-extensions|typing-inspection)==' \
  > "$pts_context/requirements.txt"
```

测试为转发和负载分别创建私有网络。只有 PostgreSQL 测试端口按 S005-U 流程绑定到回环地址。临时网络和容器随测试退出清理。HTTP 测试目标对收到的请求写入日志，用同一 Linux 主机的时钟与 PostgreSQL 租约截止时间对照。

## 验证结果

- 新回归在拓扑入口缺失时失败。
- 首次联调识别了 rootless Docker vfs 的磁盘上限。使用 Alpine 转发、目标和 PostgreSQL 容器，以及仅安装 Gateway 运行依赖的锁定平台镜像后，完成整套拓扑回归。
- Linux AMD64、rootless Docker 29.9.2、Go 1.27.5 和 PostgreSQL 17.12。A 的 mTLS 注册探测在分区期间超时，B 的直连探测成功。独立目标继续收到 A 的请求，最后一条比 8 秒租约截止早 32.2 毫秒。A 的负载和子进程在截止后 5 毫秒停止。
- 恢复前账本拒绝 B 接管。恢复后旧租约只关闭一次，B 的 token 递增，目标没有观测到两个 attempt 同时发流。强杀 B 容器并重新接入后，目标仍健康，过期的 B 租约继续拒绝替代 attempt。
- 本地 Go 竞态测试、Ruff 和 Python 构建通过。
