# SDD/TDD 循环检查点

用户已授权持续推进常规云端开发、测试、提交和 PR 更新。遵循实际工具权限及仓库约束；不把本授权当作绕过系统审批，也不擅自合并 main。无需每个开发切片重新请求启动确认。

每轮固定步骤：选择最小可验收任务 → 查源需求/更新 spec/design/tasks → 写失败测试并记录 Red → 最小实现 Green → 重构/静态检查/相关回归 → 记录环境和限制 → 更新任务/PR → 选择下一个依赖已满足的任务。遇到真实环境/凭据阻塞，保持该项 NOT_RUN 并继续不依赖它的工作。

## S005-D 检查点

Telemetry Ingest 从 `main@2b871fa` 独立推进，基于已合并的 S005-B 指标契约。已实现 ClickHouse 同步批写 ACK、gzip 接收、查询去重与冲突拒绝，并复用保守水位和完整度计算。验证见 [S005D 验证](../poc/S005D-validation.md)。S005-C 的 [PR #7](https://github.com/chkch/PTS/pull/7) 独立评审。

下一轮接入 Runner 指标上传、持久化 spool、ACK 后清理和重连补传。真实 Runner 授权和对账、Outbox 投递、P15/P17/P18 整栈验收仍待执行。

## 之前的检查点

当前：S001/S002 在 PR #1；S003-A 在 PR #2；S004-A 在 PR #3；S004-B 在 PR #4。S005-A 在 [PR #5](https://github.com/chkch/PTS/pull/5)，四项 Linux/macOS CI 均通过。本轮 S005-B 位于基于 PR #5 的 [PR #6](https://github.com/chkch/PTS/pull/6)，实现固定非累积桶、单进程封窗、批次去重、保守水位和分位区间；十组新测试通过。不擅自合并 main。

下一轮：PG 原子资源/数据租约与 ingest，随后接入真实 Runner 控制面、Native Executor 和指标 SDK。当前原型没有服务端签发 fencing、持久化恢复、遥测 ACK/CH 写入或产品级隔离；不能据此宣称生产执行、RPS/TPS 或 Scale 已完成。S003-B 随机/join/多文件仍待执行。

长期外部依赖：真实 Mac M4 16GB 整栈、Linux ARM64/AMD64 和 Scale 机器；AI 开发到达模型集成时再通过环境 Secrets 配置凭据，不影响当前非 AI 主线。当前没有后台无人值守任务；这些循环由活跃开发执行并提交检查点。
