# S005-P 任务

- [x] 复现小数分位和大样本数的秩舍入错误，修正计算并覆盖跨批样本总数超过 UInt64 的情况。
- [x] 实测 ClickHouse 拒写、Runner 恢复、后台 TTL 和指标误差，并纳入 CI 回归。
- [x] 更新验收追踪与循环检查点。

## 验证结果

- Linux AMD64、ClickHouse 25.8.1.5101 和 PostgreSQL 17.12。单分区已有两个活跃数据片时，ClickHouse 返回 `TOO_MANY_PARTS`，Gateway 返回 `UNAVAILABLE`，且存储行数保持为 2。合并后重开 Runner 队列，原键上传获 ACK，队列清空。报表合计 4 个请求，watermark 推进，数据完整。
- 恢复后台合并后，91 天前接收的行与过期数据片在 1.350 秒内清理，89 天前接收的行保留。报表请求数从 4 降到 2，并将序号缺口标记为 `incomplete`。耗时包含测试表加速的失活数据片清理。
- 1,200 个已知完成样本的计数、字节、耗时和 ART 与原始数据计算一致。四个逻辑批次经过乱序和重传形成五条存储行。补齐缺口后，watermark 推进一秒且报告恢复完整。
- 双数据库回归 417 项全部通过。Go 竞态测试、Ruff 和 Python 构建通过。

| 分位 | 原始最近秩（µs） | 报表桶区间（µs） | 用有限桶上界估算的相对误差 |
|---|---:|---|---:|
| P50 | 980 | (500, 1000] | 2.04% |
| P95 | 1950 | (1000, 2000] | 2.56% |
| P96 | 2100 | (2000, 5000] | 138.10% |
| P99 | 4900 | (2000, 5000] | 2.04% |
| P100 | 12000000 | (10000000, ∞) | 无有限上界 |

正式 Mac Local 和 Linux Scale 仍待验证，剩余范围包括整栈跨引擎精度、指标可见延迟、生产容量和补传压力。

## 复测命令

在独立测试实例设置 `PTS_TEST_CLICKHOUSE_DSN` 和 `PTS_TEST_POSTGRES_DSN`。ClickHouse 测试账号需要临时数据库和表的管理权限，包括启停合并。

```sh
uv run --locked pytest -qs tests/integration/test_clickhouse_ingest.py \
  tests/integration/test_postgres_leases.py::test_telemetry_gateway_authorizes_and_replays_through_storage_faults
```
