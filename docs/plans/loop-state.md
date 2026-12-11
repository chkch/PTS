# SDD/TDD 循环检查点

用户已授权持续推进常规云端开发、测试、提交和 PR 更新。遵循实际工具权限及仓库约束；不把本授权当作绕过系统审批，也不擅自合并 main。无需每个开发切片重新请求启动确认。

每轮固定步骤：选择最小可验收任务 → 查源需求/更新 spec/design/tasks → 写失败测试并记录 Red → 最小实现 Green → 重构/静态检查/相关回归 → 记录环境和限制 → 更新任务/PR → 选择下一个依赖已满足的任务。遇到真实环境/凭据阻塞，保持该项 NOT_RUN 并继续不依赖它的工作。

## S005-D 检查点

Telemetry Ingest 已提交 [PR #8](https://github.com/chkch/PTS/pull/8)。该切片基于已合并的 S005-B 指标契约，PR 以 S005-C 分支为评审基线，以衔接检查点和依赖锁。已实现 ClickHouse 同步批写 ACK、gzip 接收、查询去重与冲突拒绝，并复用保守水位和完整度计算。验证见 [S005D 验证](../poc/S005D-validation.md)。

下一轮接入 Runner 指标上传、持久化 spool、ACK 后清理和重连补传。真实 Runner 授权和对账、Outbox 投递、P15/P17/P18 整栈验收仍待执行。

## S005-C 检查点

当前 main 基线为 `2b871fa`。S001 至 S005-B 已合并，对应 PR #1–#6。S005-C 已提交 [PR #7](https://github.com/chkch/PTS/pull/7)，实现 PostgreSQL 宿主/节点原子额度、唯一数据行段、账户租约与隔离、持久化 fencing 和事务 Outbox。[S005C 验证](../poc/S005C-validation.md)记录真实 PostgreSQL 17.12 上的 16 项集成用例及全套回归。PR CI 已通过，待评审。

Runner 注册、停流对账、Outbox 投递和指标 SDK 待接入。正式执行前完成 B01 授权。S003-B 随机/join/多文件仍待执行。

长期外部依赖：真实 Mac M4 16GB 整栈、Linux ARM64/AMD64 和 Scale 机器；AI 开发到达模型集成时再通过环境 Secrets 配置凭据，不影响当前非 AI 主线。当前没有后台无人值守任务；这些循环由活跃开发执行并提交检查点。
