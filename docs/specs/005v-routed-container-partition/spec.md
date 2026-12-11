# S005-V 单机跨主机拓扑模拟

在 Linux rootless Docker 中保留 S005-U 的正式 Gateway、临时 PostgreSQL 和监督模式。Runner A 位于独立控制网段，经双网段 TCP 转发访问 Gateway，TLS 在 Runner 和 Gateway 之间终止。Runner B 使用另一节点证书和宿主账本额度，直连 Gateway。独立目标容器仅在负载网段接收 HTTP，记录节点、attempt、fencing token 和接收时间。

- 丢弃 Runner A 控制 TCP 的双向数据并保留已建立连接。A 的 mTLS 探测超时，B 的 mTLS 注册成功，分区期间 A 仍能向目标发流。
- 使用 8 秒租约。截止后 500 毫秒内结束监督负载和子进程。目标端记录的 A 最后一条请求不晚于该观测上限。账本在恢复前拒绝 B 抢占同一分片。
- 恢复后 A 对账恰好关闭一次旧租约。随后 B 获得更大的 fencing token，ACK 预留并向目标发流。目标记录按 attempt 验证流量没有重叠。
- 强杀 B 的整个容器，独立目标继续运行。B 以原身份在新容器内重新接入。缺少可信本地停流证据时，旧租约保持占用并拒绝替代 attempt。

该回归提供 P15–P16 单机模拟证据。跨独立内核、实际主机故障及整栈验收需要指定部署环境。
