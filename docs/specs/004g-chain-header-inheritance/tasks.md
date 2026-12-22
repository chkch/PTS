# S004-G 实施任务

- [x] Red/Green：Go Mock 按步骤记录被监视请求头的携带数，名称按规范大小写记录；配置校验拒绝非法名称、重复写法和超过 8 个。
- [x] Red/Green：`ChainSpec` 的 `headers`、`step_headers` 与校验；`header_plan`；脚本合并请求头；`HttpFaults.watch_headers`；判定对请求头的核对与 `HEADER_INHERITANCE`。
- [x] 真实 k6 在本机执行 Header 继承运行 3 次，记录判定和 Mock 按步骤的请求头计数：[验证记录](../../poc/S004G-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，这个运行随门槛一起执行。
- [ ] 超时和版本锁定等其他公共配置的继承，以及 echo 端点上的请求头另行切片。

## 验证结果

- Go HTTP Mock 的 14 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 链路回归扩展为 7 项并通过，默认 Python 回归 825 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的 Header 继承运行重复 3 次均为 PASS：约 1000 条链路中，Mock 在四个步骤上都记录到 `X-Tenant`，`X-Trace` 在登录、下单和撤销上记录到而在查询上为 0。改动后 P07 的 13 个配置全部重新运行并通过。详见[验证记录](../../poc/S004G-validation.md)。
