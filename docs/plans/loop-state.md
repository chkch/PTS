# SDD/TDD 循环检查点

用户已授权持续推进常规云端开发、测试、提交和 PR 更新。遵循实际工具权限及仓库约束；不把本授权当作绕过系统审批，也不擅自合并 main。无需每个开发切片重新请求启动确认。

每轮固定步骤：选择最小可验收任务 → 查源需求/更新 spec/design/tasks → 写失败测试并记录 Red → 最小实现 Green → 重构/静态检查/相关回归 → 记录环境和限制 → 更新任务/PR → 选择下一个依赖已满足的任务。遇到真实环境/凭据阻塞，保持该项 NOT_RUN 并继续不依赖它的工作。

当前 main 基线为 `2b871fa`。S001 至 S005-B 已合并，对应 PR #1–#6。S005-C 已提交 [PR #7](https://github.com/chkch/PTS/pull/7)，实现 PostgreSQL 宿主/节点原子额度、唯一数据行段、账户租约与隔离、持久化 fencing 和事务 Outbox。[S005C 验证](../poc/S005C-validation.md)记录真实 PostgreSQL 17.12 上的 16 项集成用例及全套回归。等待 PR CI 与评审。

下一轮推进 Telemetry Ingest 的批次 ACK、ClickHouse 写入和逻辑去重。后续接入 Runner 注册、停流对账、Outbox 投递和指标 SDK；正式执行前完成 B01 授权。S003-B 随机/join/多文件和 P15 整栈故障验收仍待执行。

长期外部依赖：真实 Mac M4 16GB 整栈、Linux ARM64/AMD64 和 Scale 机器；AI 开发到达模型集成时再通过环境 Secrets 配置凭据，不影响当前非 AI 主线。当前没有后台无人值守任务；这些循环由活跃开发执行并提交检查点。
