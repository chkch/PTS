# S006-C：WS Mock 服务端推送与 clientOrderId 事件

依据 V1.2 第 19.9 节 WS 一行中的「推送」和「clientOrderId 事件」。基线的真实场景清单里有「交易 API HTTP 请求与 WS 推送关联」，本切片在 WS Mock 上给出它的夹具：由客户端消息触发、能按 clientOrderId 关联回去的一组推送。范围是给回环 Go WS Mock 增加两种由服务端主动发出的消息，并用真实 k6 的客户端核对它们的数量和顺序。推送的延迟、丢失、重复和乱序，推送与 HTTP 请求的跨协议关联，gRPC 和 Kafka Mock 不在范围内；本机数字不是容量承诺。

## 验收契约

| ID | 条件 |
|---|---|
| F01 | `WsFaults` 新增 `events_per_order`（0–100）和 `push_every_ms`（0，或 10–60000），0 表示不推送。负数、超过 100 的事件数、10 以下或 60000 以上的间隔在 Mock 和平台两侧都被拒绝 |
| F02 | 带 `clientOrderId` 的 `msg` 是一笔订单。Mock 在决定它的应答之后推送 `events_per_order` 条事件：第 1 条是 `accepted`，最后 1 条是 `filled`，只有 1 条时就是 `accepted`，其余是 `partial_fill`。每条事件带该 `clientOrderId`。应答被丢弃或被乱序故障扣住时，事件照常推送 |
| F03 | `push_every_ms` 大于 0 时，每个订阅成功的连接每隔该间隔收到一条 `tick`，直到连接结束。订单事件和 tick 都是 `event` 消息，共用连接内递增的 `eseq` |
| F04 | 统计接口的 `events` 给出 `orders`（带 clientOrderId 的消息数）以及写出的 `accepted`、`partial_fill`、`filled` 和 `ticks` |
| F05 | 配置了订单事件时，客户端给每条消息带上由消息序号组成的 `clientOrderId`，记录每笔订单从发送到第 1 条和最后 1 条事件的时间。收到的事件不是所属订单的下一条时（顺序错、重复或订单未知）计入 bad_events；`eseq` 跳跃计入 event_gaps |
| F06 | 判定以 Mock 计数为独立依据。Mock 的事件数必须等于订单数乘以 `events_per_order`；客户端发出的订单数减去 Mock 收到的订单数在 0 到服务端断开次数之间；Mock 推送的事件数减去客户端收到的事件数在 0 到「断开次数 × events_per_order」之间；Mock 的 tick 数减去客户端收到的 tick 数在 0 到接入的连接数之间。任一项不满足为 INCONCLUSIVE。出现 bad_events 或 event_gaps 为 FAIL；没有配置 tick 却收到 tick 为 FAIL |
| F07 | 真实 k6 在本机执行两次运行各 20 秒，各重复 3 次，判定均为 PASS。订单事件运行为 100 个连接、200 msg/s、每笔 3 条事件，客户端的订单数和事件数与 Mock 相同，bad_events 和 event_gaps 为 0。tick 运行为 200 个连接、100 msg/s、每 100 毫秒一条 tick，客户端与 Mock 的 tick 数相差不超过连接数 |

订单和事件只在服务端断开连接时可能丢失：断开时在途的那条消息，以及断开的连接尚未送达的事件。每条连接结束时最多有一条已写出但未送达的 tick，所以 tick 数允许相差接入的连接数。
