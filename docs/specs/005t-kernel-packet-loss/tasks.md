# S005-T 验证

- Red：启用内核丢包分支并保留空操作时，故障阶段 mTLS 注册仍成功，测试因未触发 `DEADLINE_EXCEEDED` 而失败。
- Green：Linux AMD64 独立网络命名空间、Go 1.27.5、PostgreSQL 17.12。启用回环端口双向丢包后，mTLS 注册探测超时。8 秒租约截止后 7 毫秒完成停流。丢包期间拒绝替代 attempt，解除规则后恢复注册并完成对账，旧租约只关闭一次，替代 attempt 的 fencing token 递增。测试结束后检查 iptables 规则，未残留测试规则。
- PostgreSQL 集成回归 33 项通过，1 项双数据库用例缺 ClickHouse 跳过。默认代理模式的 Python 回归 405 项通过，12 项 ClickHouse 相关用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。

使用专用 Linux 测试机，设置 PostgreSQL 测试数据库及 Go 1.27.5：

```sh
PTS_TEST_KERNEL_DROP=1 PTS_TEST_GO=go \
  uv run --locked pytest -qs tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles
```

此模式需要 iptables 和网络管理权限。若在独立网络命名空间中执行，先启用回环接口，并通过文件系统 Unix socket 连接 PostgreSQL。
