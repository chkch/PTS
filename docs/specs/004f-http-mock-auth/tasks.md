# S004-F 实施任务

- [x] Red/Green：Go Mock 按方式签发和校验凭证；JWT 的签名、篡改和过期校验；API Key 的请求头；跨方式的凭证被拒绝；鉴权故障的签发与 `auth_fault`、`unauthorized` 计数；配置校验。
- [x] Red/Green：`HttpFaults` 的 `auth_mode` 与 `auth_fault_every`；脚本按方式携带凭证；判定核对 `unauthorized` 与 `auth_fault`。
- [x] 真实 k6 在本机执行 JWT 和 API Key 两次链路运行各 3 次，记录判定、逐步计数和 Mock 的计数：[验证记录](../../poc/S004F-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，这两个运行随门槛一起执行。
- [ ] RS256 等非对称签名、令牌刷新和过期后重新登录另行切片。

## 验证结果

- Go HTTP Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 链路回归扩展为 5 项并通过，默认 Python 回归 821 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的 JWT 和 API Key 两次运行各重复 3 次，6 次运行均为 PASS：约 1000 次登录中 250 次得到被拒绝的凭证，约 1000 次下单中 250 次得到 401 并使链路停止，Mock 的 `unauthorized` 和 `auth_fault` 都是 250。改动后 P07 的 12 个配置全部重新运行并通过。详见[验证记录](../../poc/S004F-validation.md)。
