# S004-B 双引擎快照与参数化验证

本地 Linux x86_64 / Python 3.12.14，使用 k6 2.4.0、Locust 2.48.0、Go 1.27.5。`make check` 通过 **333 Python 测试**；Go `go test -race ./...` 通过。测试先行的关键红灯是批次模块缺失与 Go `requestDigest` 缺失，修复后均转绿。

`make engine-snapshot-smoke` 启动新 Mock。每个 case 取两条不同 CSV 行，冻结 HTTP 快照，在运行时注入 Bearer 并执行签名。目标路径、查询、JSON body 都包含行参数，Mock 用长度帧摘要逐条核对 method、URI、授权头、Content-Type、签名头和 body，并独立验证签名。引擎并非通过 Python 代理发请求。

| 引擎 | case | 原生结果 | Mock wire 匹配 | Mock HTTP 失败 |
|---|---|---:|---:|---:|
| k6 | success | 2 请求 / 0 失败 | 2 / 2 | 0 |
| k6 | JSON 业务断言失败 | 2 / 2 | 2 / 2 | 0 |
| k6 | JSON 数值 1 与 1.0 等价 | 2 / 0 | 2 / 2 | 0 |
| k6 | 布尔与数值类型不匹配 | 2 / 2 | 2 / 2 | 0 |
| Locust | success | 2 / 0 | 2 / 2 | 0 |
| Locust | JSON 业务断言失败 | 2 / 2 | 2 / 2 | 0 |
| Locust | JSON 数值 1 与 1.0 等价 | 2 / 0 | 2 / 2 | 0 |
| Locust | 布尔与数值类型不匹配 | 2 / 2 | 2 / 2 | 0 |

失败 case 的服务端 HTTP 仍是 200，说明原生业务断言独立生效。八例共 16 条请求的 Mock `received/completed=16/16`、wire `matched/mismatched=16/0`。逐文件扫描脚本、配置、清单、摘要、日志均未包含测试密钥及参数值；stdout/stderr 日志为空。机器可读聚合与产物 hash 见 [S004B-linux-amd64.json](../../poc/results/S004B-linux-amd64.json)。原始产物只在 `.local/poc`，CI 上传限期 artifact。

此测试覆盖有限单用户 loopback 准确性，不证明生产 Secret 隔离、租约、统一指标、RPS/TPS、容量或 Mac M4 整栈。Linux/macOS CI 的结果以 PR checks 为准。
