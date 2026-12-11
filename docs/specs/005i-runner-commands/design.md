# S005-I 设计

Runner 命令以源 Outbox 事件 ID 为稳定键，目标节点从该事件对应的原租约得到。Worker 使用 S005-G 的回调连接写入命令表，命令和 Outbox 完成标记在同一 PostgreSQL 事务提交。部署可运行多个 Worker。空队列或短暂连接故障时等待后重试；SIGINT 或 SIGTERM 结束进程，未提交的事务由连接上下文回滚。

读取命令只返回已注册节点的未确认通知，按命令 ID 排序并限制单次读取量。每次读取都用 PostgreSQL 当前语句时间检查预留有效性，避免向 Runner 交付在排队期间过期或关闭的预留。关闭通知入队时同时移出仍待发的原预留。命令 ACK 只记录收到的事实，重复 ACK 保留首次时间。读取时直接关联原 fencing token 对应的账本行，返回原 attempt 和当前修订、绝对截止时间。消费端重试同一命令按 ID 幂等。

升级时向命令表补入已标记 `delivered` 且仍有意义的原事件。未完成事件继续由 Worker 领取，已被丢弃的预留保持终态。

## 运行

迁移到 Alembic head 后设置 `PTS_POSTGRES_DSN`，运行 `uv run --locked python -m pts_platform.runner_command_worker`。Worker 可独立于 Gateway 部署。
