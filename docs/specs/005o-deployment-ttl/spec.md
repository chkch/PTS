# S005-O Native Runner 部署停流验证

依据 V1.2 §13、§20.2 的 P15–P16，在隔离的单机部署中连接 PostgreSQL 租约账本、mTLS 控制 Gateway、Go Runner 客户端及 S005-M 监督程序。

| ID | 验收条件 |
|---|---|
| O01 | 受信账本的首发 revision 0 可绑定到 Native 租约，首次 revision 1 可续租。通用 Native Prepare 仍要求正 revision。 |
| O02 | 正常停流最多 5 秒，进程退出后才经 mTLS 确认，账本只生成一次关闭事件。 |
| O03 | 控制 Gateway 不可用时，本地执行在原截止时间发出强制停止信号。控制面恢复后，同一 Executor 以本地证据确认停流，旧 attempt 未关闭前拒绝替换。记录到期与完成清理的实际时差。 |
| O04 | 强制终止 Runner 后，监督程序清理可信进程组的任务和子进程。新进程重新注册时保留缺少可信本地证据的旧租约。 |
