# S005-F 设计

Alembic 在原节点预算表之上增加注册表，节点 ID 就是稳定 Runner ID。注册更新展示元数据，不改变宿主归属或资源预算。上层可信调用方负责绑定节点身份。预置预算和原调度存储接口保持兼容。

控制面通过 `register_runner` 注册，经 `reconcile_runner` 读取该 Runner 仍占用容量的租约快照。快照只返回完整租约键、fencing token、租约 revision 及数据库下发的绝对截止时间，包含已到期但尚未关闭的租约。可信调用方用确认 token 和原租约键调用 `confirm_runner_stopped`。校验在原关闭事务中完成，复用容量关闭、账户隔离和 Outbox 写入。

Native Executor 用 `PrepareLease` 将本地任务 ID 与 PostgreSQL 全局 fencing token 绑定。启动和续租继续使用本地任务 ID 及原 Executor API。明确收到停止指令时用 `StopLease`，它等待本地停止完成后才返回确认。重连对账用 `ConfirmLeaseStopped` 检查自然退出、已停止或 TTL 到期的任务，也等待本地清理完成。报告只认当前 Executor 中可核实的任务，重启后丢失的任务保留待对账。控制面传入数据库绝对截止时间，并遵守 S005-A 的 30 秒本地 TTL 上限。
