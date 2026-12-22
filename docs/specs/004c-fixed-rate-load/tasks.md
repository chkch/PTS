# S004-C 实施任务

- [x] Red/Green：`LoadSpec` 拒绝超过配额或不合规的配置；编译产物只含一个 constant-arrival-rate 执行器。
- [x] Red/Green：样本按秒封窗为 schema v2 批次，丢弃的迭代计入 scheduled 和 dropped，缺失、损坏或与摘要不一致时标记 incomplete；200 秒的样本不写满窗口缓冲。
- [x] Red/Green：稳态窗口跳过预热和最后一个不完整秒；判定覆盖 PASS、dropped 和偏差的 FAIL，以及指标不完整、窗口过短、缺少 Mock 依据和计数不一致的 INCONCLUSIVE。
- [x] Red/Green：`run_load` 用伪引擎核对资源统计、执行目录权限和引擎校验先于目录创建。
- [x] 真实 k6 在本机执行 100 和 500 RPS，记录判定、Mock 计数、资源和 schema v2 指标：[验证记录](../../poc/S004C-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`。CI 运行器与 Mock 和引擎共享主机，先确认判定在共享环境下稳定。

## 验证结果

- 新增的 [24 项回归](../../../tests/unit/test_engine_load.py) 先因缺少 `pts_platform.engines.load` 失败，实现后通过。`run_process` 的超时上限从 30 秒提高到 180 秒，对应的边界用例同步调整。
- 默认 Python 回归 714 项通过、264 项跳过。Ruff 和 Python 构建通过。
- 本机真实 k6 两档均为 PASS：稳态偏差 0.00%，dropped 为 0，Mock 计数与引擎逐项一致，`slo_counts` 与原始统计相同，P50/P95/P99 区间覆盖真值且宽度不超过 5% 加 1 微秒。
