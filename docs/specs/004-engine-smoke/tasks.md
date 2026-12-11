# S004-A 任务

- [x] 完整来源、最小能力和验收边界。
- [x] 锁定/校验工具并建立 Go Mock Red/Green。
- [x] Python 能力、编译和计数摘要 Red/Green。
- [x] POSIX 进程监督与子进程清理 Red/Green。
- [x] 两引擎真实 echo/fail/timeout/cancel，ground truth 对账。
- [x] 本地 329 个 Python 测试与 Go race 全回归，记录真实引擎证据。
- [x] 包构建及隔离安装后 329 测试再次通过；更新需求追踪和结果报告。

交付 [PR #3](https://github.com/chkch/PTS/pull/3)。分支 `feat/v1.2-engine-smoke`，base 为 PR #2 的 `feat/v1.2-datasets`；独立 PR 的实时 CI 状态以 checks 为准。
