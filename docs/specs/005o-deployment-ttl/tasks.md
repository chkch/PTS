# S005-O 任务

- [x] 先复现账本 revision 0 无法绑定、工作负载在截止后还能收到 SIGTERM，再修复两个入口并通过 Go 竞态测试。
- [x] 验证 mTLS、账本与监督进程的正常停流、控制链路中断和 Runner 崩溃。
- [x] 记录实际耗时和证据范围，更新验收追踪和检查点。

## 验证结果

- Linux AMD64、Go 1.27.5、PostgreSQL 17.12。普通停流及账本确认耗时 0.247 秒。关闭 Gateway 时使用 8 秒账本租约，完成本地清理时超过截止时间 5 毫秒。Runner 被 SIGKILL 后 0.134 秒内清理进程组，重启后旧租约仍占用容量。
- 正常停止和 Gateway 恢复后的确认各生成一条关闭记录。旧 attempt 未关闭前，下一 attempt 返回 `SHARD_BUSY`。确认后新 attempt 获得更高的 fencing token。
- PostgreSQL 17.12 和 ClickHouse 25.8.1.5101 双数据库回归 412 项全部通过。Go 竞态测试、Ruff 和 Python 构建通过。
- 测试使用单台 Linux AMD64 和本机 TCP 连接。剩余场景包括丢包型网络分区、Runner 暂停、主机故障、混合调度和指定环境的环境级验证。

在可创建临时 schema 的独立 PostgreSQL 实例上设置 `PTS_TEST_POSTGRES_DSN`，并将 `PTS_TEST_GO` 指向 Go 1.27.5。以下用例复用项目的 PostgreSQL fixture，使用 OpenSSL、`ps` 和 POSIX shell。

```sh
uv run --locked pytest -qs tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles
```
