# S005-L 设计

调用方为 `run_batch` 提供 `SnapshotTelemetry`，指定 SQLite 队列和 workload、分片、attempt 及 operation。项目和运行身份从原快照批次读取。

k6 用自定义 Counter 和 Trend 发出发起与完成点，启用本地 JSON 输出时关闭系统标签以去掉 URL 等字段。Locust 从请求耗时元数据生成同样的行，只保留时间、耗时和状态。可信有限任务结束后读取有界样本文件，对照引擎摘要核验完整性，统一由 S005-B Recorder 封窗并写入本地队列。采集选项关闭时沿用原执行入口。

L05：`SnapshotTelemetry.slo_thresholds_us` 是运行的冻结 SLO 阈值列表，`run_batch` 原样交给 S005-B Recorder，由 Recorder 写入 schema v2 对数桶并按该顺序累计 `slo_counts`。阈值不合法时，Recorder 在创建引擎进程和执行目录之前拒绝。引擎侧的样本格式不变，仍只提供时间、耗时和状态。
