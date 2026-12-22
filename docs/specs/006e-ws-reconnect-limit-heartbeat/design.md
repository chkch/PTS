# S006-E 设计

WS Mock 的 `Faults` 新增 `ServerPingEveryMs`，取值范围与 `PushEveryMs` 相同。登录成功后，Mock 为该连接启动一个协程，按间隔用 `WriteControl` 发送 Ping 并累计 `Heartbeat.ServerPings`；控制帧可以与其他写入并发。连接的 Pong 处理器累计 `PongsReceived`。协程与 tick 协程共用每条连接的 `done` 通道，在连接关闭前停止。

客户端脚本新增两个计数器。`onping` 收到服务端 Ping 时计入 `pts_ws_server_ping`；k6 自动回复 Pong，脚本不需要动作。连接被服务端关闭时，脚本在重连次数已达到 `maxReconnects` 的情况下计入 `pts_ws_gave_up` 并结束这条连接，否则照旧在 250 毫秒后重连。摘要新增 `gave_up` 和 `server_pings`，采集把它们汇总进 `WsStats`，摘要一致性检查覆盖这两项。

`judge_ws` 对配置了服务端断开故障的运行，把「每次断开对应一次重连」改为「每次断开对应一次重连或一次放弃」，并加上重连上限的三条规则：重连数不超过上限乘以连接数，放弃数不超过连接数，放弃的连接都已用尽重连次数。出现放弃的运行跳过稳态窗口和速率偏差的检查，其余检查不变。

服务端心跳的核对放在客户端心跳之后：Mock 的 Ping 数与客户端收到的数、与 Mock 收到的 Pong 数之差都在 0 到接入的连接数之间；没有配置服务端 Ping 时，两侧都不能出现计数。

`scripts/engine-ws-p10.py` 增加 `reconnect` 和 `heartbeat` 两组各一个配置。`reconnect-limit` 为 20 个连接、50 msg/s、每条连接收到 3 条消息后断开、允许重连 2 次，运行 10 秒；每条连接的三个周期在约 4 秒内结束。`server-heartbeat` 为 100 个连接、100 msg/s、每 5 秒一个 Ping，运行 20 秒，每条连接收到 4 个 Ping。
