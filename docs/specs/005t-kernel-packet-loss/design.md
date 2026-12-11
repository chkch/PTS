# S005-T 设计

复用 S005-Q 和 S005-S 的部署夹具、8 秒租约及 PostgreSQL 隔离和对账断言。默认用例沿用用户态代理。设置 `PTS_TEST_KERNEL_DROP=1` 时，Runner 直连 Gateway，测试使用 iptables OUTPUT 链回环规则丢弃 TCP 源端口或目标端口等于当前 Gateway 端口的封包，范围限定在 127.0.0.1。规则只覆盖故障阶段，在断言失败时同样撤销。Linux CI 使用专用临时 runner 的 sudo。本机可使用具备网络管理权限的独立网络命名空间。
