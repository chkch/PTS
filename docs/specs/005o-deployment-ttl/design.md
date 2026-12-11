# S005-O 设计

从 PostgreSQL 使用首发 fence、revision 和绝对截止时间。仅账本绑定入口允许 revision 0，沿用严格递增的续租规则。到期时直接向私有进程组发 SIGKILL。主动停止继续使用 SIGTERM 和有界宽限期。

部署回归使用真实 PostgreSQL、mTLS Gateway、离线签发的 Runner 客户端证书和真实监督程序。测试进程使用固定 shell 工作负载记录进程标识，覆盖正常停止、Gateway 断开重启和 Runner SIGKILL。测试核对账本状态、同一任务的替换约束与关闭事件。
