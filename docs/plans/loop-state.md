# SDD/TDD 循环检查点

用户已授权持续推进常规云端开发、测试、提交和 PR 更新。遵循实际工具权限及仓库约束；不把本授权当作绕过系统审批，也不擅自合并 main。无需每个开发切片重新请求启动确认。

每轮固定步骤：选择最小可验收任务 → 查源需求/更新 spec/design/tasks → 写失败测试并记录 Red → 最小实现 Green → 重构/静态检查/相关回归 → 记录环境和限制 → 更新任务/PR → 选择下一个依赖已满足的任务。遇到真实环境/凭据阻塞，保持该项 NOT_RUN 并继续不依赖它的工作。

当前：S001/S002 在 PR #1；S003-A 在 PR #2；S004-A 在 PR #3；S004-B 在 [PR #4](https://github.com/chkch/PTS/pull/4)，四项 Linux/macOS CI 均通过。本轮 S005-A 位于基于 PR #4 的 [PR #5](https://github.com/chkch/PTS/pull/5)，提供可信本地 Go Native Executor 的 Prepare/Start/Status/Stop/Close 和本地 TTL 停止原型；八组测试、Go race 十轮通过。不擅自合并 main。

下一轮：统一指标 SDK 和 PG 原子资源/数据租约，随后接入真实 Runner 控制面与 Native Executor。当前原型没有服务端签发 fencing、持久化恢复、命令 ACK 或产品级隔离；不能据此宣称生产执行、RPS/TPS 或 Scale 已完成。S003-B 随机/join/多文件仍待执行。

长期外部依赖：真实 Mac M4 16GB 整栈、Linux ARM64/AMD64 和 Scale 机器；AI 开发到达模型集成时再通过环境 Secrets 配置凭据，不影响当前非 AI 主线。当前没有后台无人值守任务；这些循环由活跃开发执行并提交检查点。
