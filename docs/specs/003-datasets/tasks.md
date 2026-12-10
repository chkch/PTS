# S003-A 任务

- [x] 编写来源、规格、范围及设计。
- [x] Loop 1：严格 CSV/JSONL、schema/nullable/limits、immutable metadata，记录 Red/Green。
- [x] Loop 2：默认敏感和受限脱敏预览，记录 Red/Green。
- [x] Loop 3：纯分片计划、范围绑定、Reader 耗尽策略，记录 Red/Green。
- [x] 参数数据 → S002 → loopback HTTP 契约；make check：274 passed。
- [x] 打包及隔离安装 wheel 后 274 个测试回归。

交付：[PR #2](https://github.com/chkch/PTS/pull/2)。分支：`feat/v1.2-datasets`，PR base 为 `feat/v1.2-preflight-foundation`（PR #1），避免在主线尚未合并时重复审阅前置改动。CI 实时状态以对应 PR checks 为准。
