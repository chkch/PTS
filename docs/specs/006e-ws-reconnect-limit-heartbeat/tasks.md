# S006-E 实施任务

- [x] Red/Green：Go Mock 在登录后按间隔发送 Ping，统计写出的 Ping 和收到的 Pong，连接结束后停止；配置校验。
- [x] Red/Green：客户端计数放弃的连接和服务端 Ping；`WsFaults` 的 `server_ping_every_ms` 与校验；采集与摘要一致性；判定的重连上限规则、放弃后跳过稳态检查、服务端心跳核对和 `UNEXPECTED_PING`。
- [x] 真实 k6 在本机执行重连上限和服务端心跳两次运行各 3 次，记录判定、两侧计数和资源：[验证记录](../../poc/S006E-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-ws-p10`，这两个运行随门槛一起执行。

## 验证结果

- Go WS Mock 的 11 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- WS 回归扩展为 73 项并通过，默认 Python 回归 811 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的两次运行各重复 3 次，6 次运行均为 PASS：重连上限运行中每条连接被断开 3 次、重连 2 次后放弃，20 条连接共断开 60 次、重连 40 次、放弃 20 次；服务端心跳运行中 Mock 写出 400 个 Ping，客户端收到 400 个，Mock 收到 400 个 Pong。改动后 P10 的 19 个配置全部重新运行并通过。详见[验证记录](../../poc/S006E-validation.md)。
