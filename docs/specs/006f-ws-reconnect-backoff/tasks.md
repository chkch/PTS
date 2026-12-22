# S006-F 实施任务

- [x] Red/Green：Go Mock 按客户端标识计时每次重连，从服务端断开到同一客户端再次登录；按重连序号累计次数和最小、最大间隔；不带标识的登录不计时。
- [x] Red/Green：`WsSpec` 的重连延迟、上限与延迟表；脚本按延迟表重连并在登录时带标识；判定的 PASS、`RECONNECT_DELAY` 和 `MOCK_COUNT_MISMATCH`。
- [x] 真实 k6 在本机执行退避运行 3 次，记录判定、Mock 计时的各次重连间隔和资源：[验证记录](../../poc/S006F-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-ws-p10`，退避运行随门槛一起执行。
- [ ] 评估对一次运行的总重连速率设限：k6 的 VU 之间没有共享状态，需要在 Go 专用执行器里实现。

## 验证结果

- Go WS Mock 的 12 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- WS 回归扩展为 78 项并通过，默认 Python 回归 816 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的退避运行重复 3 次均为 PASS：Mock 计时的三次重连间隔分别不小于 250、500 和 1000 毫秒，且比配置的延迟最多多 4 毫秒。改动后 P10 的 20 个配置全部重新运行并通过。详见[验证记录](../../poc/S006F-validation.md)。
