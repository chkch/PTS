# S004-J Mock 的 TLS 验证

Apple M4（10 个逻辑 CPU），macOS 26.1，Python 3.12.11。Mock 是仓库内的 Go HTTP Mock 和 WS Mock，二进制交叉编译后在主机回环上原生运行，以 `-tls` 启动，每次启动重新生成根证书。引擎的版本是 k6 2.4.0，TLS 配置运行在用该版本的源码提交 `dd9395906d` 和 Go 1.27.5 构建的二进制上，原因见下文。每次运行使用独立的 namespace，负载由平台的 `LoadSpec`、`ChainSpec` 或 `WsSpec` 描述，URL 的协议是 `https` 或 `wss`。

## 配置

| 运行 | 负载 | 运行时长 |
|---|---|---|
| https-100 | echo，100 RPS | 20 秒 |
| order-chain-https | 订单链路，每秒 50 条，四步 | 20 秒 |
| tls-100 | 100 个连接，100 msg/s | 20 秒 |

三个运行都没有配置故障。

## 结果

各重复 3 次，加上完整门槛中的各 1 次。

| 运行 | 判定 | 稳态速率 | 握手数 | TLS 1.3 上的请求数 |
|---|---|---|---:|---|
| https-100 | 4 次均为 PASS | 100.0 RPS，偏差 0 | 12 | 2002–2003 |
| order-chain-https | 4 次均为 PASS | 50.0 条/秒，偏差 0 | 24 | 4002–4006 |
| tls-100 | 4 次均为 PASS | 99.93–100.0 msg/s | 102 | 102 |

请求数包含脚本自己向管理接口发出的请求。https-100 的请求数是 2000–2001 个 echo 请求加 2 个管理请求；order-chain-https 是 1000–1001 条链路的四步加 2 个管理请求；tls-100 的 102 个请求是 100 次 WebSocket 升级和 2 个管理请求。wss 运行中 100 个连接全部登录并订阅，发出 1898–1899 条消息，收到的应答数与发出数相同。三次运行的 dropped 和不完整标记都是 0 或否，没有请求经 TLS 1.2 协商。引擎 CPU 时间为 1.20–2.41 秒（https-100）、1.95–3.10 秒（order-chain-https）和 1.08–1.73 秒（tls-100）。

握手数远少于请求数：https-100 预分配 10 个 VU，完成 12 次握手；order-chain-https 预分配 50 个 VU，完成 24 次握手，其中各有 2 次来自脚本对管理接口的访问。k6 在连接上复用握手，没有为每个请求重新握手；wss 的每个连接各握手一次，加上管理接口的 2 次，共 102 次。

## 没有根证书时

引擎没有拿到根证书时，Mock 的证书被拒绝。对同一个 TLS Mock 的一次探测请求里，k6 返回状态 0、错误码 1000，错误为 `x509: “127.0.0.1” certificate is not trusted`。平台一侧不会发出这样的运行：走 TLS 的规格缺少根证书时，运行器在启动引擎前以 `TLS_AUTHORITY_REQUIRED` 拒绝。

## 引擎二进制

锁定的官方 macOS 版 k6 2.4.0 由 Go 1.26.11 构建。Go 1.26 在 macOS 上不读 `SSL_CERT_FILE`，把所有证书交给系统校验器，只认钥匙串里的根证书。实测官方二进制在设置了这个变量并带上根证书时仍然报上面的错误。`GODEBUG=x509usefallbackroots=1` 也不能让它读取该文件。

Go 1.27 起设置 `SSL_CERT_FILE` 就改用 Go 自己的校验器并读取文件，但只有主模块声明 `go 1.27` 或更高的程序才默认开启。用 Go 1.27.5 构建的 k6 2.4.0 需要同时设置 `GODEBUG=x509sslcertoverrideplatform=1`：只设置 `SSL_CERT_FILE` 时仍报 `certificate is not trusted`，两项都设置时请求返回 200，去掉根证书后报 `certificate is not trusted`。运行器为每个 TLS 运行写入这两项。

## 回归

- 新增 7 项 Python 回归，默认回归 838 项通过、264 项跳过，Ruff、格式检查和 Python 构建通过。
- Go HTTP Mock 的 16 项和 WS Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 连续 10 次通过。
- 改动后 P07 的 18 个配置和 P10 的 21 个配置全部重新运行并通过，其中明文配置运行在官方二进制上。

## 范围

只验证了一种 https 负载、一种 https 链路和一种 wss 连接与消息的组合，规模都在本机配额之内。根证书是一次性的，只用于回环上的 Mock，不涉及平台自己的证书、mTLS 或客户端证书。协商出的版本只有 TLS 1.3，TLS 1.2 的路径只有 Mock 的 Go 回归覆盖，没有经 k6 验证。TLS 握手的开销没有单独测量：三个 TLS 配置没有同负载的明文对照。TLS 配置的引擎二进制不是锁定的官方文件，源码相同而工具链不同，这个差异对负载结果的影响没有测量。FD、RSS、Linux 密度和每秒 500–2000 个连接的建连速率仍需一台 Linux 主机。Mock 和 k6 在同一台主机上运行，结果不是容量承诺。

## 复测命令

```sh
scripts/build-k6-go127.sh
uv run --locked --group engines python scripts/engine-load-p07.py https
uv run --locked --group engines python scripts/engine-ws-p10.py tls
```

报告写入 `.local/poc/load-p07-<id>/report.json` 和 `.local/poc/ws-p10-<id>/report.json`。TLS 运行的记录带 `tls: true`，`mock_truth.tls` 是 Mock 的握手数和按版本的请求数；报告的 `tls_engine` 字段写明所用的引擎二进制。默认回归中的 `tests/unit/test_engine_load.py`、`test_engine_chain.py`、`test_engine_ws.py` 和 `test_engine_boundaries.py` 覆盖配置、运行器和判定。
