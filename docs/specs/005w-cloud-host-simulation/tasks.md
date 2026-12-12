# S005-W 执行与验证

在具备 Docker BuildKit、OpenSSL、Python 3.12、uv 和仓库 `.go-version` 指定的 Go 的 Linux 主机运行以下命令。可以通过 `PTS_TEST_GO` 指定 Go 可执行文件的绝对路径。

```sh
scripts/runner-host-simulation.sh
```

脚本使用锁文件中 Gateway 所需的 Python 依赖构建 Alpine 镜像，静态编译 Go 测试 Runner 和监督程序，启动临时 PostgreSQL 17.12。脚本结束时清理本次测试的容器、网络和本地镜像标签。唯一发布的端口是绑定回环地址的临时 PostgreSQL 端口，供宿主机的 pytest 使用。容器共享 Linux 内核和时钟，Gateway 和 Runner 使用独立 PID 与网络命名空间。

可把 pytest 路径和选项传给脚本，例如执行 PostgreSQL 租约文件下的原有部署用例和两种拓扑。

```sh
scripts/runner-host-simulation.sh --tb=short tests/integration/test_postgres_leases.py
```

## 验证结果

- 新拓扑断言在 Gateway 仍只接入数据库网段时先失败。rootless Docker 使用 vfs，本轮选择 Alpine 容器并静态编译 Go，以减少复制的容器层。
- Linux AMD64、rootless Docker 29.9.2、Go 1.27.5 和 PostgreSQL 17.12。双 Runner、Gateway、数据库、中继和目标分别具备独立的 PID 与网络命名空间。分区时 A 的 mTLS 探测超时，B 注册成功，目标仍收到 A 的流量。
- A 的 Go Runner 保持暂停时，监督进程在 8 秒租约截止后 12.9 毫秒完成停流。目标端最后一次收到 A 的请求比截止早 5.9 毫秒。链路恢复前账本拒绝 B 接管，恢复后旧租约只关闭一次，B 的 token 递增，目标未观测到流量重叠。
- 强杀 B 容器后目标健康。B 在新容器用原节点证书接入后，账本仍保留旧租约并拒绝替代 attempt。
- 本地 Python 回归 480 项通过，12 项 ClickHouse 相关用例跳过。Ruff、Shell 语法和 Python 构建通过。
