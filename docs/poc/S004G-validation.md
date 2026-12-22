# S004-G HTTP 链路的 Header 继承验证

Apple M4（10 个逻辑 CPU），macOS 26.1，k6 2.4.0，Python 3.12.11。Mock 是仓库内的 Go HTTP Mock；本机没有 Go，测试在 Docker 的 Go 1.27.5 中以 `-race` 运行，二进制交叉编译后在主机回环上原生运行。每次运行使用独立的 namespace，并在启动 k6 之前向 Mock 写入要监视的请求头。

## 配置

运行 20 秒，每秒 50 条链路，每条链路依次登录、下单、查询和撤销。公共请求头是 `X-Tenant: demo` 和 `X-Trace: chain`；查询步骤去掉 `X-Trace`，撤销步骤把它改为 `cancel`。Mock 监视这两个请求头。

## 结果

重复 3 次，加上完整门槛中的 1 次，4 次运行均为 PASS。每次运行 1000–1001 条链路全部成功，稳态速率 50.0 链路/秒，dropped 为 0。

Mock 按步骤记录的、携带各请求头的请求数如下，以 1000 条链路的一次为例：

| 步骤 | 请求数 | `X-Tenant` | `X-Trace` |
|---|---:|---:|---:|
| 登录 | 1000 | 1000 | 1000 |
| 下单 | 1000 | 1000 | 1000 |
| 查询 | 1000 | 1000 | 0 |
| 撤销 | 1000 | 1000 | 1000 |

公共请求头到达了每一步，查询步骤确实没有发送 `X-Trace`，撤销步骤发送了覆盖后的值。引擎 CPU 时间为 1.77–2.26 秒。

## 回归

- Go HTTP Mock 的 14 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。新增回归核对按步骤的计数、名称按规范大小写记录，以及非法名称、同一名称的两种写法和超过 8 个名称被拒绝。
- Python 的链路回归扩展为 7 项并通过，覆盖公共请求头、单步覆盖和去掉的校验与计划、脚本的合并顺序、`watch_headers` 的校验，以及判定对请求头的核对。默认 Python 回归 825 项通过、264 项跳过，Ruff 和格式检查通过。
- 改动后 P07 的 13 个配置全部重新运行并通过。

## 范围

只验证了两个公共请求头在链路的四个步骤上的继承、覆盖和去掉；漏斗的概率统计见 [S004-H](S004H-validation.md)。超时和版本锁定等其他公共配置的继承，以及 echo 端点上的请求头没有涉及；请求头的值没有被 Mock 核对，只核对了是否携带。Mock 和 k6 在同一台主机上运行，结果不是容量承诺。

## 复测命令

```sh
make mock-build && uv run --locked --group engines python scripts/engine-load-p07.py chain
```

报告写入 `.local/poc/load-p07-<id>/report.json`，这个运行的记录带 `headers`、`step_headers` 和 Mock 的 `mock_truth.chain.headers`。默认回归中的 `tests/unit/test_engine_chain.py` 覆盖配置、脚本编译和判定；Go Mock 的回归由 `make mock-test` 运行。
