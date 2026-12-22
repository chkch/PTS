# S004-D 实施任务

- [x] Red/Green：Go Mock 的配置冻结与取值校验；错误、限流、超时、断连和延迟按序号或窗口生效，优先级正确，ground truth 与应答一致；真实连接上的断连不返回状态行。
- [x] Red/Green：`LoadSpec` 的故障字段和 POST 约束；结果点汇总与 incomplete 判定。
- [x] Red/Green：故障运行的 PASS、`FAULT_COUNT_MISMATCH`、`MOCK_COUNT_MISMATCH` 和 `DELAY_NOT_OBSERVED`。
- [x] 真实 k6 在本机执行错误状态、限流、超时、断连四次故障运行和一次 200 毫秒延迟运行，记录判定、Mock 计数、客户端结果分布和资源：[验证记录](../../poc/S004D-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，与 S004-C 共用同一入口。

## 验证结果

- 负载回归扩展为 [38 项](../../../tests/unit/test_engine_load.py) 并通过，覆盖故障配置校验、结果点采集和判定；Go HTTP Mock 的 10 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 默认 Python 回归 778 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的错误状态、限流、超时、断连四次故障运行和 200 毫秒延迟运行各重复 3 次，15 次运行均为 PASS；客户端的状态码分布、超时数和断连数与 Mock 逐项相同，延迟运行的 P50 为 200.2–200.3 毫秒。详见[验证记录](../../poc/S004D-validation.md)。
