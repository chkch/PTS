# S006-C 设计

WS Mock 的 `Faults` 新增 `EventsPerOrder` 和 `PushEveryMs`。读循环解析消息时读取 `clientOrderId`；一条带它的 `msg` 在应答处理完毕后推送事件，不论应答是发出、被丢弃还是被乱序故障扣住。`orderEvents` 按配置给出事件名：第 1 条 `accepted`，最后 1 条 `filled`，中间是 `partial_fill`。

每条连接有一个事件序号 `eseq`，订单事件和 tick 共用。读循环和 tick 协程都会推送，所以序号在连接的写锁内分配，和写入一起完成。订阅成功后，Mock 为该连接启动一个协程，按 `push_every_ms` 的间隔推送 `tick`；连接结束时协程先于连接关闭停止，但已计数的最后一条 tick 可能来不及送达。

`Stats` 新增 `Events`：`Orders` 在收到带 clientOrderId 的消息时递增，其余四项在写出对应事件时递增。计数不依赖写入是否成功，与应答的计数方式相同。

`WsFaults` 是严格的 pydantic 模型，字段与 Go 一一对应。编译出的客户端脚本从配置得知 `events_per_order`：大于 0 时每条消息带 `clientOrderId`，由消息序号组成，并记下发送时间。收到 `event` 时，脚本按 `clientOrderId` 找到订单，核对这条事件是否为该订单的下一条，并在第 1 条和最后 1 条事件上记录耗时；`tick` 只计数。脚本为每个连接保存上一个 `eseq`，重连后从 1 重新开始。

采集把订单、事件、tick、bad_events 和 event_gaps 汇总进 `WsStats`，并把两条耗时趋势保留为原始整毫秒值。摘要一致性检查覆盖这五个计数。

`judge_ws` 在故障检查之后核对推送：先以 Mock 的计数为依据核对数量，数量不符为 INCONCLUSIVE；随后 bad_events、event_gaps 和未配置的 tick 为 FAIL。各数量差的容忍范围来自服务端断开时的在途损失，见规格。

`scripts/engine-ws-p10.py` 增加 `push` 一组的两个配置。`order-events` 为 100 个连接、200 msg/s、每笔 3 条事件，客户端每秒发出 200 笔订单并收到 600 条事件。`ticks` 为 200 个连接、100 msg/s、每 100 毫秒一条 tick，客户端每秒发出 100 条消息并收到 2000 条 tick。
