# S006-E WS 重连上限与服务端心跳验证

Apple M4（10 个逻辑 CPU），macOS 26.1，k6 2.4.0，Python 3.12.11。Mock 是仓库内的 Go WS Mock；本机没有 Go，测试在 Docker 的 Go 1.27.5 中以 `-race` 运行，二进制交叉编译后在主机回环上原生运行。每次运行使用独立的 namespace，并在启动 k6 之前向 Mock 写入配置。

## 配置

| 运行 | 连接数 | 消息速率 | 配置 | 运行时长 |
|---|---:|---|---|---|
| reconnect-limit | 20 | 50 msg/s | 每条连接收到 3 条消息后由服务端断开，允许重连 2 次 | 10 秒 |
| server-heartbeat | 100 | 100 msg/s | Mock 每 5 秒向每条已登录的连接发送一个 Ping | 20 秒 |

## 结果

各重复 3 次，加上完整门槛中的各 1 次，两个配置共 8 次运行均为 PASS，计数在每次运行中都相同。

| 运行 | 指标 | 结果 |
|---|---|---|
| reconnect-limit | 客户端建立的连接 | 60，即 20 个初始连接加 40 次重连，与 Mock 接入数相同 |
| reconnect-limit | 服务端断开 | 60 次，每条连接 3 次 |
| reconnect-limit | 重连 | 40 次，每条连接 2 次，等于重连上限 |
| reconnect-limit | 放弃 | 20 条连接，每条连接在第三次断开后放弃 |
| reconnect-limit | 发出并得到应答的消息 | 180 条，每条连接每轮 3 条；缺失、重复和超时为 0 |
| server-heartbeat | Mock 写出的 Ping | 400 个，每条连接 4 个 |
| server-heartbeat | 客户端收到的 Ping | 400 个 |
| server-heartbeat | Mock 收到的 Pong | 400 个 |

重连上限运行中，20 条连接在约 4 秒内各自完成三轮「连接、登录、3 条消息、被断开」，之后不再发送消息；按设计，这个运行不核对稳态速率。服务端心跳运行中，k6 收到 Ping 后自动回复 Pong，脚本没有额外动作；消息的稳态速率为 99.93–100.0 msg/s。引擎 CPU 时间为 0.29–0.37 秒（reconnect-limit）和 0.79–1.61 秒（server-heartbeat）。

## 回归

- Go WS Mock 的 11 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过，`go vet` 和 `gofmt` 无告警。新增回归核对 Mock 按间隔写出 Ping、收到客户端自动回复的 Pong，并在连接结束后停止心跳。
- Python 的 WS 回归扩展为 73 项并通过，覆盖 `server_ping_every_ms` 的校验、脚本中的计数器、采集与摘要一致性、重连上限的三条规则、放弃后跳过稳态检查，以及服务端心跳的核对。默认 Python 回归 811 项通过、264 项跳过，Ruff 和格式检查通过。
- 改动后 P10 的 19 个配置全部重新运行并通过。

## 范围

重连的退避见 [S006-F](S006F-validation.md)；对一次运行的总重连速率仍没有限制。重连上限没有与建连速率、乱序等故障组合验证。服务端心跳只在明文回环上验证，间隔为 5 秒；基线要求的 20 秒间隔下每条连接在 45 秒内只收到 1–2 个 Ping，本验证用更短的间隔取得更多样本。结果不是容量承诺。

## 复测命令

```sh
make mock-build
uv run --locked --group engines python scripts/engine-ws-p10.py reconnect,heartbeat
```

报告写入 `.local/poc/ws-p10-<id>/report.json`，这两个运行的记录在 `client` 下带 `gave_up` 和 `server_pings`，在 `mock_truth.heartbeat` 下带 Mock 的计数。默认回归中的 `tests/unit/test_engine_ws.py` 覆盖脚本编译、采集和判定；Go Mock 的回归由 `make mock-test` 运行。
