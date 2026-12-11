# S005-B 设计

`pts_platform.metrics` 定义冻结的 `MetricPoint`/`MetricBatch`，严格检查 UTC 秒、schema 版本、counter 与桶计数。SDK `Recorder` 以项目/运行/工作负载/分片/attempt 为固定上下文，将 scheduled/sent/dropped/completed 事件写入内存窗口；`flush_before` 返回不可变 batch，sequence 从 1 单调递增，watermark 表示已封闭的最后一秒。晚于封窗的事件继续记录，早于封窗的事件直接拒绝。

纯聚合函数先用 `(project,run,workload,shard,attempt,sequence)` 对批次去重，重复内容必须完全一致。按 sequence 重建每个生产者历史，缺号和显式 incomplete 都传到结果。调用方可给出预期 `(shard,attempt)` 清单，缺少生产者即 incomplete；无清单时不能推断未知分片。多个生产者的可见 watermark 取最小值；不同 attempt 是独立数据，不能覆盖。计数和桶只在去重后相加。极大稀疏 sequence 只线性检查现有批次，不展开缺口。

固定桶按上界闭区间：0、100、250、…、10000000 微秒，最后一桶为大于 10000000 的 overflow。分位数采用第 `ceil(q*n)` 个样本落入桶的区间，返回 lower/upper，不制造比桶精度更精确的值。ART 是总微秒除以完成样本数；无样本时返回 null。
