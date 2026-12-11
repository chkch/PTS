# S005-S 验证

- 旧实现复现首发与续租两种失败。Runner 暂停超过对应截止 500 毫秒时，进程仍存活。
- Linux AMD64 部署回归使用 Go 1.27.5 和 PostgreSQL 17.12。8 秒首发租约在 Runner 暂停且截止后 500 毫秒时已确认整个进程组停止。数据库在 Runner 恢复前仍拒绝替代 attempt，恢复后只关闭一次旧租约，替代 attempt 获得更高 fencing token。
- Go 续租回归在 Runner 暂停时确认工作负载越过旧截止，在延长后的截止后 500 毫秒时已停止。恢复后 Executor 返回 `EXPIRED` 和已确认的 revision。错误 fencing token 与重复 revision 均被拒绝。

```sh
make native-test
uv run --locked pytest -qs tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles
```

部署回归需要为独立数据库设置 `PTS_TEST_POSTGRES_DSN`，并将 `PTS_TEST_GO` 指向 Go 1.27.5。
