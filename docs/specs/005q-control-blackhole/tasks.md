# S005-Q 任务

- [x] 补充故障注入规格，复用现有 PostgreSQL 部署回归。
- [x] 在转发器继续放行时运行新增断言，确认测试因注册未超时而失败。
- [x] 启用双向静默丢弃，验证本地 TTL、账本保留和恢复对账。

## 验证结果

- Linux AMD64、Go 1.27.5、PostgreSQL 17.12、ClickHouse 25.8.1.5101。控制流确认预留后，静默丢弃期间经转发器注册超时，直连 Gateway 注册成功。Runner 未报告控制流断开，工作负载及子进程在 8 秒租约截止后 5 毫秒完成清理。
- 恢复转发前，账本保留旧租约，替代 attempt 返回 `SHARD_BUSY`。恢复后，同一 Runner 对账产生一条关闭事件，后续 attempt 获得更高 fencing token。
- 双数据库回归 417 项通过。Go 竞态测试、Ruff、Python 构建和 k6/Locust 冒烟及快照回归通过。

## 复测命令

本用例随 GitHub 的 `postgres-leases` 作业运行。在独立 PostgreSQL 实例上设置 `PTS_TEST_POSTGRES_DSN` 和 `PTS_TEST_GO` 后可单独复测。

```sh
uv run --locked pytest -qs tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles
```
