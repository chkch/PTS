# S004-A HTTP Mock / 双引擎验证

本轮在 Linux x86_64 / Python 3.12.14 实测，工具为 k6 2.4.0、Locust 2.48.0、Go 1.27.5。本切片是受控 loopback 执行 POC，不是正式容量或产品执行服务。

## 测试先行证据

- Go Mock：初始 NewHandler 返回 404，Echo/Stats 与 Bounded/Invalid 两组失败；实现后 3 组通过，`go test -race ./...` 无数据竞争。
- 能力/编译/摘要：17 failed / 288 passed → 305 passed。未知控制拒绝，缺失/错误计数或非零退出不通过。
- 进程监督：5 failed / 305 passed → 310 passed。真实本地子进程验证超时、取消、日志上限与忽略 TERM 的后代停止。
- Harness：5 failed / 310 passed → 315 passed。显式 fake binaries 仅验证目录、版本、摘要和退出语义，不把它们当成引擎能力证据。
- 边界复查：10 failed / 319 passed → **329 passed**。拒绝 NaN/Infinity/非数值/过长超时、错误日志配额与低端口。

最终复查另补两引擎 HTTP 失败错误分类断言，先观察 2 个失败，再修正为 HTTP_FAILURE（区别于无业务失败的 ENGINE_EXIT_ERROR）；缺原生计数不默认补零。最终 `make check` 静态/格式和 Python 全套 329 tests 通过。Go 的 3 组测试独立计数，不混入 Python 数量。`uv build` 成功，隔离安装构建 wheel 后再次 329 tests 通过；实际读取 sdist 清单确认未包含 .local/.venv 缓存或二进制。

## 真实引擎结果

通过 `make engine-smoke` 启动本轮编译的 Go Mock；每例独立 namespace、单用户、每轮一 HTTP 请求，关闭重定向。成功/HTTP 500 各限定 3 请求，超时/取消使用最多 20 请求的慢端点，取消必须先观察到真实请求。

| 引擎 | case | 执行结果 | Mock received/completed/failed |
|---|---|---|---|
| k6 | success | COMPLETED；引擎 3 / 0 失败 | 3 / 3 / 0 |
| k6 | http_failure | FAILED；引擎 3 / 3 失败 | 3 / 3 / 3 |
| k6 | timeout | TIMED_OUT | 4 / 3 / 0 |
| k6 | cancel | CANCELED | 1 / 0 / 0 |
| Locust | success | COMPLETED；引擎 3 / 0 失败 | 3 / 3 / 0 |
| Locust | http_failure | FAILED；引擎 3 / 3 失败 | 3 / 3 / 3 |
| Locust | timeout | TIMED_OUT | 4 / 4 / 0 |
| Locust | cancel | CANCELED | 1 / 0 / 0 |

超时/取消时不伪造最终引擎计数；Mock completed 是服务端已处理计数，和 received 可不同。停止返回后再次观察未出现新请求。此结果不证明完整控制面停流 SLA、失联 TTL 或分布式故障恢复。

机器可读报告：[S004-linux-amd64.json](../../poc/results/S004-linux-amd64.json)，含版本、锁文件/Mock 二进制 SHA256、每例执行时长、计数、脚本/摘要/日志 hash。原始产物在本次工作区 `.local/poc/engines-a66d2f4d7dd44d23bbb3b3dc8c1d6bb4/`；CI 同类产物上传到 engine-conformance artifact（7 天）。原始二进制/日志不提交 Git。

## 工具来源与限制

k6 官方 release 的四种架构 URL/SHA256 固定于 `engines/tools.lock.json`，安装脚本验证后只提取 k6 二进制到 `.local/bin`；Locust 在根 uv.lock 的可选 engines group 锁定，基础开发不强制加载它。Go 使用 `.go-version`；云端官方 Linux amd64 归档 `https://go.dev/dl/go1.27.5.linux-amd64.tar.gz` 校验为 `174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91`，未覆盖系统同名命令。

当前只声明 HTTP、有限迭代、1 用户、停止；不支持动态 RPS/TPS、分布式或其他协议，也不将 Locust wait_time 当全局开放 RPS。引擎原生计数摘要不是平台 metrics schema v1/统一直方图；Go Mock 是研发夹具，不是 SUT 监控。

完整 S002/S003 执行快照到两引擎的编译、运行时 Secret 注入、Go Runner/租约、PG/CH、RPS 精度、Mac M4 16GB 和 Linux Scale 后续验证。P01/P07/P16 等环境级验收仍 NOT_RUN。CI 的 Linux/macOS 实际结果以 PR checks 为准，不能替代 M4 整栈或真实 Scale。

提交报告 SHA256：`dfaade5dbea60b5cbbad15b35b2d97560cb232e04d439f8031e34dc8c6d7c01b`。
