# S005-A 设计

新建独立 Go 模块 `poc/native-executor`，不将研发原型混入 HTTP Mock。Executor 持有 run map；每条 run 有互斥锁保护的状态、fencing token、revision、deadline、进程和 done 通知。Prepare/Start/Renew/Stop/Status 是本地 API，不开放网络或可信凭据入口。

Start 使用 `exec.Cmd`、独立进程组、最小环境、`/dev/null` stdin/stdout/stderr 与 0700 目录。租约监控在 deadline 醒来并重新检查当前 revision/deadline；过期标 EXPIRED 后先 TERM、短暂等待，再 KILL 整个进程组。正常退出后也清理残留后代。Stop/Close 与监控竞争时只允许一个终态。

工作目录由 Executor 根目录及严格 run ID 构造；Prepare 拒绝根目录内同名已有路径，避免覆盖。能力仅声明 darwin/linux 的 Native；`UpdateWorkload` 返回显式不支持。
