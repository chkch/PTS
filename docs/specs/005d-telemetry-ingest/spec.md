# S005-D Telemetry Ingest 批次 ACK 与 ClickHouse 去重

依据 V1.2 §8.2、§8.3，关联 FR17、P17、P18。复用 S005-B schema v1 和聚合契约。内部入口接受已授权的 project/run/workload 及一组该作用域的批次，支持 UTF-8 JSON 和 gzip JSON。成功时返回每个已写入的逻辑批次键，供 Runner 据此清理 spool。

| ID | Given / When / Then |
|---|---|
| I01 | 给定合法批次集合，ClickHouse 完成一次同步批写后返回 ACK，包含 project/run/workload/shard/attempt/sequence。写失败或确认丢失时，调用方保留原批次并可重传。 |
| I02 | 给定编码错误、无效指标、跨作用域、空集合或超限数据，写入前拒绝。请求体及解压体各限 4 MiB，每次最多 64 个批次。 |
| I03 | 给定重传、乱序或重连，报表按完整键去重后再聚合。相同键的不同内容在同次上传中拒绝，若跨次写入则报表返回冲突。 |
| I04 | 给定 heartbeat、缺号、显式 incomplete 或缺失的预期生产者，报表沿用 S005-B 保守水位及完整度。其他项目、运行或工作负载不参与报表。 |
| I05 | 单次查询最多返回 1,024 个逻辑批次和 32 MiB 响应数据，超限返回错误。批次记录按数据库接收时间保留 90 天，由 ClickHouse TTL 异步清理。 |

交付受信任的内部接收和查询接口、ClickHouse 建表和集成测试。Runner 网络认证、spool、后台队列、列式明细、日志和时序查询 API 在后续切片实施。P17/P18 的吞吐与分位精度实测仍待完成。
