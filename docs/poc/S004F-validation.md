# S004-F HTTP Mock 的 JWT 与 API Key 鉴权验证

Apple M4（10 个逻辑 CPU），macOS 26.1，k6 2.4.0，Python 3.12.11。Mock 是仓库内的 Go HTTP Mock；本机没有 Go，测试在 Docker 的 Go 1.27.5 中以 `-race` 运行，二进制交叉编译后在主机回环上原生运行。每次运行使用独立的 namespace，并在启动 k6 之前向 Mock 写入鉴权方式和故障间隔。

## 配置

两次运行各 20 秒，每秒 50 条链路。每条链路依次登录、下单、查询和撤销；每第 4 次登录得到的凭证会被 Mock 拒绝。

| 运行 | 鉴权方式 | 凭证 | 被拒绝的凭证 |
|---|---|---|---|
| order-chain-jwt | `jwt` | Mock 签发的 HS256 JWT，放在 `Authorization: Bearer` | 60 秒前就过期的 JWT |
| order-chain-apikey | `apikey` | 随机 API Key，放在 `X-API-Key` | 没有登记的 API Key |

## 结果

各重复 3 次，加上完整门槛中的各 1 次，两个配置共 8 次运行均为 PASS，每次运行的计数相同。

| 运行 | 指标 | 结果 |
|---|---|---|
| 两种方式 | 登录 | 1000–1001 次，全部成功 |
| 两种方式 | 得到被拒绝凭证的登录 | 250 次，Mock 的 `auth_fault` 为 250 |
| 两种方式 | 下单 | 1000–1001 次，750–751 次成功，250 次得到 401 |
| 两种方式 | 查询和撤销 | 各 750–751 次，全部成功 |
| 两种方式 | 链路 | 1000–1001 条，750–751 条成功，250 条在下单处停止 |
| 两种方式 | 稳态速率 | 50.0 链路/秒，偏差 0.00% |

每次运行中，Mock 的 `unauthorized` 为 250，与 `auth_fault` 和客户端看到的 401 数相同。被拒绝的下单都使用了登录刚返回的凭证，所以链路正好在登录之后的第一步停止，之后的查询和撤销没有发出。两种方式的其余计数与 S004-E 的无故障链路相同，dropped 为 0，引擎 CPU 时间为 2.16–2.33 秒。

## 回归

- Go HTTP Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。新增回归核对 JWT 的结构、签名和过期校验，被篡改的令牌和另一种方式的凭证都被拒绝，API Key 只在 `X-API-Key` 中被接受，以及鉴权故障的签发与计数。
- Python 的链路回归扩展为 5 项并通过，覆盖 `auth_mode` 的取值、脚本按方式携带凭证，以及判定对未被注入的拒绝判为 FAIL。默认 Python 回归 821 项通过、264 项跳过，Ruff 和格式检查通过。
- 改动后 P07 的 12 个配置全部重新运行并通过。

## 范围

JWT 只支持 HS256，密钥是公开的夹具密钥；RS256 等非对称签名、令牌刷新和过期后重新登录没有实现。鉴权故障只在登录时按序号注入，没有随机抽取。链路步骤上的 HTTP 层故障、延迟和限流仍只作用于 echo 端点；Header 继承见 [S004-G](S004G-validation.md)。Mock 和 k6 在同一台主机上运行，结果不是容量承诺。

## 复测命令

```sh
make mock-build && uv run --locked --group engines python scripts/engine-load-p07.py chain
```

报告写入 `.local/poc/load-p07-<id>/report.json`，鉴权方式的运行记录在 `faults` 里带 `auth_mode` 和 `auth_fault_every`，Mock 的计数在 `mock_truth.chain`。默认回归中的 `tests/unit/test_engine_chain.py` 覆盖脚本编译和判定；Go Mock 的回归由 `make mock-test` 运行。
