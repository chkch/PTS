# S006-D 实施任务

- [x] Red/Green：Go Mock 按秒记录连接接入，首个连接确定起点，`ramp` 与接入数一致；配置不变时的统计与此前相同。
- [x] Red/Green：`WsSpec` 的 `connect_rate_per_s` 与时长校验；脚本按速率错开建连，截止时间、关闭定时器和 `maxDuration` 包含爬坡；判定的 PASS、`CONNECT_RATE` 和 `MOCK_COUNT_MISMATCH`。
- [x] 真实 k6 在本机执行每秒 100 个和每秒 20 个连接的两次运行各 3 次，记录判定、Mock 的每秒接入数、稳态速率和资源：[验证记录](../../poc/S006D-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-ws-p10`，建连速率运行随门槛一起执行。
- [ ] 在 Linux 主机上按基线的 500–2000/s 分阶段验证建连速率，属于 P08。

## 验证结果

- Go WS Mock 的 10 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- WS 回归扩展为 69 项并通过，默认 Python 回归 807 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的两次建连速率运行各重复 3 次，6 次运行均为 PASS：1000 个连接按每秒 100 个建立，Mock 记录每秒 99–102 个；200 个连接按每秒 20 个建立，Mock 记录每秒 19–21 个。稳态速率偏差不超过 0.15%。改动后 P10 的 17 个配置全部重新运行并通过。详见[验证记录](../../poc/S006D-validation.md)。
