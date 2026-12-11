# S005-U 单机容器部署预验收

在同一 Linux Docker 主机的私有网络中运行 PostgreSQL、Python mTLS Gateway 和 Go Native Runner。Gateway 使用正式入口，Runner 使用 S005-S 部署回归驱动启动监督进程和测试负载。使用单独签发的节点证书和临时账本。

- Runner 注册并 ACK 预留后，正常停流和账本确认须在 5 秒内完成。
- 重启 Gateway 容器后，使用原证书重新通过 mTLS 注册探测。
- 只断开 Runner 的测试网络。Gateway 和 PostgreSQL 继续运行。Runner 在 8 秒租约截止时强制停止负载和子进程，回归允许 500 毫秒观测误差。恢复前账本继续隔离旧 attempt 并拒绝替代 attempt。
- 恢复网络后，原 Runner 对账只关闭一次旧租约，替代 attempt 的 fencing token 必须递增。
- 所有容器按测试生命周期启动和清理。Gateway 只在私有网络提供控制接口。P15–P16 跨主机和整机故障验收仍待独立主机环境。
