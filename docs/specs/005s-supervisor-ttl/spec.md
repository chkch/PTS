# S005-S 独立监督进程硬 TTL

| ID | 验收条件 |
|---|---|
| S01 | 监督进程在启动工作负载前接收首个租约截止时间。在 Runner 收到 SIGSTOP 时，仍于截止时向专属进程组发送 SIGKILL。Linux PostgreSQL 部署回归在截止后 500 毫秒内确认进程组已停止。 |
| S02 | Executor 继续验证 fencing token、递增 revision 和延长后的截止。监督进程仅在旧截止前安装有效的延长，并确认安装。收到确认后 Executor 才提交新 revision 和截止。通信失败时终止 lifeline，监督进程执行停流。 |
| S03 | 成功续租后，在暂停 Runner 的情况下，工作负载和子进程越过旧截止继续运行，在新截止停止。恢复 Runner 后，正常收集 EXPIRED 状态。 |
| S04 | 暂停且进程组已清理时，账本仍隔离旧 attempt。恢复后，同一 Runner 完成停流对账，只产生一次关闭事件，替代 attempt 使用更高 fencing token。 |

管道只连接同机 Runner 和监督进程，截止时间以 Unix 纳秒传输，监督进程以本地单调计时器执行，Runner 自身的计时器继续作为后备。Runner 与监督进程须成对重新构建并部署。自然退出、显式停止和 Runner 崩溃继续清理整个专属进程组，停止宽限期最多持续至租约截止。P15–P18 整栈验收仍为 `NOT_RUN`。
