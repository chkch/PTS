# S005-R 任务

- [x] 定义 Runner 暂停、旧租约隔离与恢复对账的验收条件。
- [x] 先断言在截止后 500 毫秒内完成停流，复现暂停导致的失败。
- [x] 将暂停期间的进程状态采样、账本隔离以及恢复后的停流对账纳入 PostgreSQL 部署回归。

## 验证结果

- Linux AMD64、Go 1.27.5、PostgreSQL 17.12。8 秒租约截止后约 18 毫秒和 511 毫秒，工作负载、子进程和监督进程均存活。Runner 暂停会挂起进程内 TTL 定时器，监督进程仍持有开放的 lifeline。
- 暂停期间账本保留旧租约，替代 attempt 返回 `SHARD_BUSY`，关闭事件为零。SIGCONT 后约 10 毫秒观测到清理完成，同一 Runner 随后完成对账，关闭事件恰好一条，替代 attempt 获得更高 fencing token。

- Python 本地 405 项通过，12 项 ClickHouse 相关用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。

## 复测命令

在独立 PostgreSQL 实例上设置 `PTS_TEST_POSTGRES_DSN` 和 `PTS_TEST_GO`。使用 `-s` 查看暂停期间的进程状态和恢复后的清理耗时。

```sh
uv run --locked pytest -qs tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles
```
