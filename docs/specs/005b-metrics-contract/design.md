# S005-B 设计

`pts_platform.metrics` 定义冻结的 `MetricPoint`/`MetricBatch`，严格检查 UTC 秒、schema 版本、counter 与桶计数。SDK `Recorder` 以项目/运行/工作负载/分片/attempt 为固定上下文，将 scheduled/sent/dropped/completed 事件写入内存窗口；`flush_before` 返回不可变 batch，sequence 从 1 单调递增，watermark 表示已封闭的最后一秒。晚于封窗的事件继续记录，早于封窗的事件直接拒绝。

纯聚合函数先用 `(project,run,workload,shard,attempt,sequence)` 对批次去重，重复内容必须完全一致。按 sequence 重建每个生产者历史，缺号和显式 incomplete 都传到结果。调用方可给出预期 `(shard,attempt)` 清单，缺少生产者即 incomplete；无清单时不能推断未知分片。多个生产者的可见 watermark 取最小值；不同 attempt 是独立数据，不能覆盖。计数、桶和 SLO 计数只在去重后相加。极大稀疏 sequence 只线性检查现有批次，不展开缺口。

分位数采用第 `ceil(q*n)` 个样本落入桶的区间，返回 lower/upper，不制造比桶精度更精确的值。ART 是总微秒除以完成样本数；无样本时返回 null。桶按上界闭区间，最后一桶为溢出桶。

v1（仅历史读取）的固定上界为 0、100、250、…、10000000 微秒，共 22 桶。

v2（ADR 24，Recorder 的唯一写入格式）的上界为 `ceil(100 × 1.05^i)`，用整数运算 `100 × 21^i / 20^i` 逐个生成，直到仍不超过 10000000 微秒，共 236 个边界。不足 100 微秒的样本进入下限以下桶 `[0, 100]`，超过末边界的样本进入溢出桶，共 237 桶。`histogram_schema` 取 2。向上取整使每个桶的宽度最多比 5% 多 1 微秒。

v2 每个 `MetricPoint` 携带 `slo_counts`。每次完成记录让所有「耗时不超过阈值」的位置加一。每个 `MetricBatch` 只保存一份非空的冻结阈值列表 `slo_thresholds_us`，保留原顺序。每个点的计数长度须与列表一致，计数随阈值增加而不减，并落在直方图允许的范围内。聚合对 schema 和阈值逐项核对，值或顺序不同均拒绝合并，再对去重后的计数逐位求和。v1 的 JSON 沿用原格式，重传不会因增加空字段而触发同键异内容冲突。v1 分位区间仍取 v1 桶上下界。

`Aggregate.judge(q, limit_us)` 使用批次冻结的阈值。显式传入 `slo_thresholds` 时必须与冻结列表逐项一致，否则返回 `METRIC_SLO_MISMATCH`。缺少预期分片、序号断档、上游标记不完整或无完成样本时，结果为 INCONCLUSIVE。数据完整且限值在冻结列表中时，不超过限值的计数达到最近秩 `ceil(q × n)` 为 PASS，否则为 FAIL。其余限值使用 q 分位的桶区间。区间整体在限内为 PASS，整体在限外为 FAIL，跨越限值或没有上界为 INCONCLUSIVE。
