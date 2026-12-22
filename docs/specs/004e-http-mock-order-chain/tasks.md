# S004-E 实施任务

- [x] Red/Green：Go Mock 的四个链路端点，令牌和订单号校验的先后，业务码应答，`biz_error_every` 故障，重复撤销，`chain` 计数。
- [x] Red/Green：`ChainSpec` 的校验；脚本以令牌和订单号串联四步并按业务码判定成功；按步骤采集、事务记录与摘要一致性；判定的 PASS、`MOCK_COUNT_MISMATCH`、`CHAIN_BROKEN`、`FAULT_COUNT_MISMATCH`、`RATE_DEVIATION`、`DROPPED_ITERATIONS`、`STEADY_WINDOW_TOO_SHORT` 和 `METRICS_INCOMPLETE`。
- [x] 真实 k6 在本机执行无故障和带业务码故障的两次链路运行各 3 次，记录判定、每一步的计数、事务计数和资源：[验证记录](../../poc/S004E-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，链路运行随门槛一起执行。
- [ ] 漏斗的概率统计（P06）和复杂场景编排（FR05）另行切片。

## 验证结果

- Go HTTP Mock 的 12 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 新增的 4 项链路回归通过，默认 Python 回归 820 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的两次链路运行各重复 3 次，6 次运行均为 PASS：无故障运行中约 1000 条链路四步全部成功；每第 4 次下单业务失败的运行中，约 1000 次下单里 250 次业务失败，之后的查询和撤销各约 750 次，失败链路数等于业务失败数。稳态速率都是 50.0 链路/秒。改动后 P07 的 10 个配置全部重新运行并通过。详见[验证记录](../../poc/S004E-validation.md)。
