# S005-C PostgreSQL 原子资源与数据租约验证

基线为 `main@2b871fa`，环境为 Linux x86_64、Python 3.12.14，使用官方 `postgres:17.12` 容器。

- Red。先运行 `tests/integration/test_postgres_leases.py`，因租约模块尚不存在而在收集阶段失败。首轮实现后，错误 schema 摘要样本被 S003-A 模型提前拒绝。修正样本后，用另一份合法 schema 元数据验证了账本对版本摘要的检查。
- Green。16 项真实 PostgreSQL 用例通过。覆盖共享宿主与节点预算、跨宿主并发、单分片独占、项目内唯一行段、摘要和行数固定、账户占用与隔离、数据耗尽、fencing、续租 revision、过期缓冲、迁移重跑、重新连接后的幂等，以及注入 Outbox 写入错误后的申请和释放回滚。
- 回归。设置 `PTS_TEST_POSTGRES_DSN` 后执行 `make check`，Ruff 与 359 项 Python 测试通过。Python sdist 和 wheel 构建通过，Alembic 可生成离线升级 SQL。GitHub Actions 的 `postgres-leases` job 使用同版数据库执行集成测试。

本地复现时，在独立 PostgreSQL 测试库上设置 `PTS_TEST_POSTGRES_DSN` 并运行以下命令。测试用户须能够创建和删除测试 schema。未设置连接串时，常规测试会显式跳过 PostgreSQL 用例。

```bash
uv run --locked pytest -q tests/integration/test_postgres_leases.py
```

P15 的 Runner 停流、网络分区和跨服务恢复仍为 NOT_RUN。当前证据覆盖数据库事务和租约生命周期。生产授权、Outbox 投递、账户对账、Telemetry Ingest 及 ClickHouse 验收由后续切片完成。
