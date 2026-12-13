# B02 固定发布命令的逐连接授权

- `AuthorizeConnection` 使用 mTLS 证书绑定的节点身份。正式计划开关须开启。发布命令还要求节点在显式配置的 `published_snapshot_test_nodes` 中，测试节点集合默认为空。控制流仍使用既有能力声明和投递门槛。
- 按命令 ID、节点、fencing token 和请求的原计划摘要重检。命令须处于已暂存、未确认且未被替换状态，租约须有效且未请求停止。发布命令的内部重检默认拒绝，显式许可时仍要求提供原计划摘要。
- PostgreSQL 在项目和租约锁内核对原计划、发布引用、快照摘要和固定数据集绑定，重检原发起成员的当前角色及原项目、环境、计划摘要和完整 origin 集合的审批。通过时提交脱敏连接审计，再返回空响应。后续请求重新判定。
- 缺少匹配命令、节点不符或租约无效时返回 `NOT_FOUND/RUNNER_COMMAND_NOT_FOUND`。请求格式错误返回 `INVALID_ARGUMENT/INVALID_CONNECTION_AUTHORIZATION`，正式计划开关关闭返回 `PERMISSION_DENIED/FORMAL_PLAN_DISABLED`。摘要或计划不符返回 `FAILED_PRECONDITION/EXECUTION_PLAN_INVALID`，角色或审批失效返回 `PERMISSION_DENIED` 及既有原因码。存储和成员目录异常沿用固定 `UNAVAILABLE` 错误码。其他异常返回固定的 `INTERNAL/CONNECTION_AUTHORIZATION_FAILED`。
- 验证使用合成证书、隔离 PostgreSQL 与本机 mTLS，覆盖旧正式命令兼容和现有测试投递/ACK。逐连接 RPC 只返回决策，Go Runner 发布命令执行、密钥解析和目标连接均不在本轮范围。
