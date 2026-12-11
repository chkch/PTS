# S005-D Telemetry Ingest 验证

基线为 `main@2b871fa`，环境为 Linux x86_64、Python 3.12.14、官方 ClickHouse 25.8.1.5101。Cloud 的 Docker 存储配额不足以解包镜像，本地用同一发行版二进制启动独立的 loopback 测试实例。

- Red。接收与 ClickHouse 契约用例先落地，首次收集因接收模块尚未实现而失败。
- Green。12 项接收/报表边界测试及 8 项真实 ClickHouse 测试通过。覆盖同步 ACK、提交后确认丢失、数据库拒绝、gzip 解压上限、乱序、同键重复和冲突、跨客户端并发、作用域隔离、保守水位、分组后限额、直方图与 UInt64 往返。
- 回归。配置 ClickHouse 后执行 `make check`，独立分支的 Ruff 和 363 项 Python 测试通过；接入 S005-C 评审基线后，同时连接 PostgreSQL 17.12 和 ClickHouse，379 项 Python 测试通过；`uv build` 通过。GitHub Actions 的 ClickHouse ingest 工作流用同版镜像执行真实数据库测试。

在独立测试实例上设置 `PTS_TEST_CLICKHOUSE_DSN`，再运行以下命令。测试账户须能创建和删除临时数据库。常规测试在未设置连接串时会显式跳过 ClickHouse 用例。

```bash
uv run --locked pytest -q tests/integration/test_clickhouse_ingest.py
```

P17/P18 保持 NOT_RUN。此次确认批写、重传和报表结果的功能语义，尚未验证生产吞吐、补传压力、TTL 实际清理时延或跨引擎分位误差。测试模拟提交成功后客户端丢失确认，未注入真实网络分区。
