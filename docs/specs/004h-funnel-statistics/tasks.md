# S004-H 实施任务

- [x] Red/Green：Go Mock 按 seed 和尝试序号抽取业务失败；相同的 seed 在新的 namespace 里复现相同的失败数，不同的 seed 给出不同的失败数；取值校验。
- [x] Red/Green：`biz_error_rate_bp` 的校验；Wilson 区间和转化率统计；判定的 PASS 和 `FUNNEL_ESTIMATE`，`funnel` 的内容。
- [x] 真实 k6 在本机执行漏斗运行 3 次，记录判定、每一步的转化率和下单失败率的区间：[验证记录](../../poc/S004H-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，这个运行随门槛一起执行。
- [ ] 多 API 并发、条件分支和漏斗的报告展示（P06 的其余部分）另行切片。

## 验证结果

- Go HTTP Mock 的 15 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。本机没有 Go，交叉编译的原生二进制用于本机验证。
- 链路回归扩展为 9 项并通过，默认 Python 回归 827 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的漏斗运行重复 3 次均为 PASS：约 1000 次下单中 273 次业务失败，失败率 27.3%，99.9% 的置信区间为 22.9%–32.1%，配置的 25% 在区间内。改动后 P07 的 14 个配置全部重新运行并通过。详见[验证记录](../../poc/S004H-validation.md)。
