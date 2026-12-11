# S005-A Native Executor 本地租约验证

Go 1.27.5、Linux x86_64 实测，独立模块 `poc/native-executor`。先写九组测试，首次运行因 Executor/Spec/Status 未定义而 Red；后续取消上下文的 Close 测试连续三次失败，修复后 `go test -race -count=10 ./...` 连续通过，随后接入仓库 `make native-test` 与 Linux/macOS CI。

测试涵盖：Prepare/Start/正常退出、重复任务与错误输入、启动失败终态、启动前过期拒绝；本地 deadline 到期无需控制面续租即可停止；旧 token/重复 revision 拒绝、合法延长期限生效、终态不可复活；主动 Stop、Close 终止忽略 TERM 的后代，调用方取消 Close 后仍对所有任务发出停止；父进程秘密环境未继承，stdin/stdout/stderr 不落盘。Stop 和租约到期均检查心跳文件停止增长。

本切片仅是可信本地进程原型。Fencing token 尚无 PG 签发/持久化，全局唯一性、跨重启恢复、命令幂等 ACK、资源配额、容器隔离和生产密钥防护不在此次验收范围。`UpdateWorkload` 明确返回不支持；不能把本地 Go 测试当成 Runner 注册/调度、Mac M4 整栈、停流 SLA 或 Scale 结果。
