# B02 已发布 HTTP 快照的受控 mTLS 投递

- 仅当正式计划已启用、可信服务构造参数 `published_snapshot_test_nodes` 显式包含证书绑定的已注册节点，且初始 `ready` 同时声明 `FORMAL_PLAN_V1` 和 `PUBLISHED_SNAPSHOT_V1`（协议枚举值 4），Gateway 才查询该节点的已发布快照。测试节点默认集合为空，Gateway CLI 和现有 Go Runner 保持原能力。旧客户端仍按原能力接收普通通知和普通正式计划。
- 投递前在 PostgreSQL 原项目锁和租约锁内核对暂存绑定、有效租约、当前成员角色及原环境、原计划摘要和完整 origin 集合的审批。不匹配时拒绝投递。继续使用正式命令的节点隔离、独立 ACK 和未确认重放语义。
- 沿用 `FormalPlan` 消息。原计划摘要写入 `plan_sha256`，规范 origin 写入 `target_origin`；`snapshot_json` 使用完整的固定发布快照，包括原快照 `digest` 及 `payload.publication` 的项目、请求、版本、内容摘要和发布状态。分片输入携带原固定数据集引用、行段和读取策略。后续发布版本不影响已暂存命令。
- `AuthorizeConnection` 对符合测试节点门槛的已暂存发布命令使用[固定发布命令的逐连接授权](../b02-published-connection-recheck/spec.md)。普通正式计划继续使用既有逐连接授权和可信 IP/端口限制。测试接收端核对消息、授权决策及投递 ACK。
