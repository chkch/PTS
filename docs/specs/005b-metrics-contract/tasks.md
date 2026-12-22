# S005-B 循环任务

- [x] Red/Green 1：固定桶、严格 DTO、单窗口 SDK 计数与封窗。
- [x] Red/Green 2：重复、冲突、乱序、gap、watermark 与 incomplete。
- [x] Red/Green 3：ART 与合并桶分位区间；UInt64 边界及溢出不污染封窗。
- [x] 全套静态检查、回归和验证记录。
- [x] V1.2 修订同步（2026-12-15）：Red/Green 实现 M07–M10（schema v2、`slo_counts`、门禁口径、v1/v2 混读），并用 schema v2 批次回归 005d、005e 和 005k 的批次校验。
- [ ] 依赖 PR 的 Linux/macOS CI 与评审。

## 验证结果（指标 schema v2）

- Red：新增契约测试在旧实现上因缺少 `BUCKET_COUNTS`、`BUCKET_UPPERS_V2_US` 和 `PASS`/`FAIL`/`INCONCLUSIVE` 在收集阶段失败。
- Green：[契约测试](../../../tests/unit/test_metrics_contract.py) 30 项通过。v2 的 236 个边界与独立的有理数计算逐个相同；每个桶的宽度不超过 5% 加 1 微秒，实测最宽为 105→111 微秒桶的 5.71%。`slo_counts` 在去重后逐位求和；v1 与 v2 批次、不同阈值列表的批次合并时分别返回 `METRIC_SCHEMA_MIXED` 和 `METRIC_SLO_MISMATCH`。门禁用例覆盖精确 PASS/FAIL、区间 PASS/FAIL、跨限和无上界的 INCONCLUSIVE，以及 v1 历史数据的宽区间。
- 依赖切片：spool 回归核对 schema v2 批次连同 `slo_counts` 的上传正文与入队正文逐字节相同；ingest 回归核对 schema v2 上传按原键 ACK 并原样保存 `slo_counts`，桶长度或 SLO 计数不合规的批次不写入，v1 与 v2 的存储行在同一报告中被拒绝合并。
- 默认 Python 回归 688 项通过、263 项依赖外部数据库或部署的用例跳过。Ruff、Python 构建（`uv build`）通过。ClickHouse 集成用例已改为 v2 区间，本地无测试 DSN，由 `clickhouse-ingest` CI 执行。
