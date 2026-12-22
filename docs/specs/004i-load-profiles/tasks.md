# S004-I 实施任务

- [x] Red/Green：`LoadSpec` 的两种负载模式及其校验，运行时长由模式推出；`levels` 与 `profile_windows`；`ramping-arrival-rate` 脚本；开始时间的采集；判定的 PASS 与 `PROFILE_DEVIATION`。
- [x] 真实 k6 在本机执行阶梯和突发两次运行各 3 次，记录每一级的实测速率：[验证记录](../../poc/S004I-validation.md)。
- [ ] 在 CI 的 `engine-smoke` 作业中接入 `make engine-load-p07`，这两个运行随门槛一起执行。
- [ ] 在线调压及其 revision/ACK（B04）、长稳（P11）另行切片。

## 验证结果

- 负载回归扩展为 48 项并通过，默认 Python 回归 831 项通过、264 项跳过，Ruff 和 Python 构建通过。
- 本机真实 k6 的阶梯和突发运行各重复 3 次均为 PASS：阶梯三级 100、300、500 RPS 的实测速率为 99.9–100.0、300.0 和 492.2–500.0；突发峰顶 500 RPS 实测 499.0–500.0，基线 50 RPS 实测 49.3–50.3。改动后 P07 的 16 个配置全部重新运行并通过。详见[验证记录](../../poc/S004I-validation.md)。
