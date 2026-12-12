# S005-X 执行与验证

在 Linux Docker 上复用云端独立主机模拟。脚本默认运行含混合分片的 `isolated-hosts` 用例，PostgreSQL CI 也运行此入口。

```sh
scripts/runner-host-simulation.sh
```

如果 Go 可执行文件不在 PATH 上，用 `PTS_TEST_GO` 指定绝对路径。脚本的依赖和容器清理见 [S005-W 执行说明](../005w-cloud-host-simulation/tasks.md)。

## 验证结果

- 新断言先失败。目标收到的请求带有节点、attempt 和 token，缺少分片标识。测试夹具接通分片标识后按完整身份匹配目标请求。
- Linux AMD64、rootless Docker 29.9.2、Go 1.27.5 和 PostgreSQL 17.12。目标在控制分区期间观察到两个分片交错发流，接管开始后另一分片继续发流。同一分片的旧 attempt 先停流并完成单次对账，随后只观察到较新 token 的接管流量。三个预留使用同一固定版本，行段分别为 [0, 1)、[1, 2)、[2, 3)。
- 完整云端 Python 回归 480 项通过，12 项依赖 ClickHouse 的用例跳过。独立主机用例观测到 A 在硬 TTL 截止后 9.0 毫秒完成停流。Go 竞态测试、Ruff、Shell 语法和 Python 构建通过。
- 单独复跑脚本默认入口通过。A 在截止后 12.2 毫秒完成停流。目标端旧 attempt 最后一条请求与新 attempt 第一条请求相隔 1,113.8 毫秒，共收到并行分片 188 条请求。
