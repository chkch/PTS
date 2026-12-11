# S005-A：可信本地 Go Native Executor

只实现控制面失联时的本地运行边界，不接入 PG、调度器、认证、真实业务目标或生产执行。Linux/Darwin 上受信任进程使用独立目录、最小环境、单独进程组；不可信脚本不得交给此模式。

## 验收契约

| ID | 条件 |
|---|---|
| N01 | Prepare 校验 run ID、绝对可执行文件、有限命令和 0–30 秒本地租约；只创建私有工作目录，重复 run ID 拒绝 |
| N02 | Start 仅执行 Prepared，Status 可观察 PREPARED/RUNNING/COMPLETED/FAILED/STOPPED/EXPIRED；启动失败保留失败状态 |
| N03 | 到期不等控制面指令，终止进程组及后代，返回 EXPIRED；停止主动终止并清理，返回 STOPPED |
| N04 | RenewLease 仅接受当前 fencing token、严格递增 revision、未来且有界的 deadline；已过期不能续租或复活 |
| N05 | Stop 仅接受当前 token；重复停止幂等，旧 token 不能停止新任务；Close 停止所有本地进程 |
| N06 | 不继承父进程秘密环境；stdin 关闭，输出不落盘；不支持 UpdateWorkload 时明确拒绝 |

本切片不承诺进程组逃逸隔离、强制 CPU/RAM 限额、跨重启恢复或全局租约唯一性。Fencing 的全局令牌须由后续 PG 事务签发，当前仅执行本地单调检查。
