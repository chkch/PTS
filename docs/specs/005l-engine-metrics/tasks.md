# S005-L 实施任务

- [x] 覆盖桶边界、摘要不一致及缺失或损坏输出。
- [x] 接入 k6 和 Locust 快照入口与 SQLite 队列。
- [x] 运行双引擎真实回归和双数据库回归，更新循环检查点。
- [x] V1.2 修订同步：S005-B M07–M10 就绪后完成 L05。

## 验证结果（L05，指标 schema v2）

- Red/Green：[快照入口回归](../../../tests/unit/test_engine_snapshot_batch.py) 先因 `SnapshotTelemetry` 不接受 `slo_thresholds_us` 失败，接入后通过。k6 和 Locust 两种入口各用伪引擎写入样本，核对上传批次为 schema v2，`slo_counts` 按冻结顺序为 `(2, 1)`，完成数为 2；阈值为负时在创建执行目录前返回 `METRIC_SLO_INVALID`。
- 真实双引擎（macOS arm64，k6 2.4.0、Locust 2.48.0，回环 JSON 目标，冻结阈值 1 微秒和 1 秒）：两个引擎均完成 2 个请求、0 个失败，批次为 schema v2，`slo_counts` 为 `(0, 2)`。P100 区间 k6 为 (172, 180] 微秒（宽度 4.65%），Locust 为 (1265, 1328] 微秒（宽度 4.98%）。
- `scripts/engine-snapshot-smoke.py` 已接入同样的阈值和区间宽度校验；本机没有 Go，未运行依赖 Go Mock 的完整冒烟，由 `engine-smoke` CI 执行。
