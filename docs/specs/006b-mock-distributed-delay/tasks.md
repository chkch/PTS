# S006-B 实施任务

- [x] Red/Green：两种 Mock 的分布延迟按 seed 和序号取样，上限 2000 毫秒；配置校验；直方图 ground truth 计入每个被回应的请求，取整为 0 毫秒的样本也计入；同 seed 复现、不同 seed 不同。
- [x] Red/Green：`HttpFaults` 和 `WsFaults` 的校验；HTTP 完成点的 `answered` 标签与被回应请求的原始耗时；WS 每条已应答消息的原始往返时间；`check_delays` 的最近秩比较与两个判定的 PASS、`DELAY_NOT_OBSERVED` 和 `MOCK_COUNT_MISMATCH`。
- [x] 真实 k6 在本机执行 HTTP 和 WS 的分布延迟运行各 3 次，记录判定、两侧分位数、平均开销和资源：[验证记录](../../poc/S006B-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07` 和 `make engine-ws-p10`，分布延迟运行随两个门槛一起执行。

## 验证结果

- Go HTTP Mock 的 11 项回归和 Go WS Mock 的 8 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 负载回归扩展为 42 项、WS 回归扩展为 57 项，另有 6 项 `check_delays` 回归，全部通过。默认 Python 回归 795 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的 HTTP 和 WS 分布延迟运行各重复 3 次，6 次运行均为 PASS；客户端的 P50、P90、P99 与 Mock 的对应值相差不超过 2 毫秒，平均开销为 0.7–0.9 毫秒。改动后 P07 的 8 个配置和 P10 的 13 个配置全部重新运行并通过。详见[验证记录](../../poc/S006B-validation.md)。
