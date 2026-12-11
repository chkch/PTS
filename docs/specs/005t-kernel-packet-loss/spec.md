# S005-T Linux 内核丢包回归

来源为 V1.2 §15 P15/P16。本切片使用单台 Linux 上的 Go Native Runner、独立监督进程、mTLS Gateway 和 PostgreSQL 租约账本。

- 已建立控制流并确认预留命令后，给 Gateway 的 IPv4 回环 TCP 端口双向注入 100% 丢包。隔离期间新的 mTLS 注册探测应超时，丢包生效后原工作负载及子进程应仍存活，随后在截止后 500 毫秒内停止。
- 丢包期间，旧 attempt 应保持隔离，替代 attempt 应被拒绝。解除丢包后，注册探测应成功，原 Runner 应能对账并只关闭旧租约一次。替代 attempt 应取得更高 fencing token。
- Linux PostgreSQL CI 启用内核丢包用例。启用后安装或撤销规则失败应使测试失败。
- 单机内核丢包为 P15/P16 的部分证据。跨主机分区、主机故障、混合调度和指定环境整栈验收继续待办。
