# S006-C 实施任务

- [x] Red/Green：Go Mock 的订单事件按配置推送，事件名和顺序正确；应答被丢弃时事件照常推送；tick 按间隔到达并带连续的 `eseq`，连接结束后停止；`events` 计数与写出的事件一致；配置校验。
- [x] Red/Green：`WsFaults` 的字段与校验；客户端脚本带 `clientOrderId`、关联事件、记录首末事件耗时、检测错序和 `eseq` 跳跃；采集与摘要一致性；判定的 PASS、`EVENT_MISMATCH`、`UNEXPECTED_EVENT` 和 `MOCK_COUNT_MISMATCH`。
- [x] 真实 k6 在本机执行订单事件和 tick 两次运行各 3 次，记录判定、两侧计数、事件耗时和资源：[验证记录](../../poc/S006C-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-ws-p10`，推送运行随门槛一起执行。

## 验证结果

- Go WS Mock 的 9 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- WS 回归扩展为 64 项并通过，默认 Python 回归 802 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的订单事件和 tick 运行各重复 3 次，6 次运行均为 PASS：订单事件运行中客户端与 Mock 的订单数和事件数相同，错序和空洞为 0；tick 运行中客户端收到的 tick 与 Mock 相差不超过 1 条。改动后 P10 的 15 个配置全部重新运行并通过。详见[验证记录](../../poc/S006C-validation.md)。
