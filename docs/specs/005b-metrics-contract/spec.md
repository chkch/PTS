# S005-B：统一指标 SDK 与聚合契约

范围是单进程、可验证的纯 Python 指标契约；不接入引擎 output、Runner 网络、spool 或 ClickHouse。依据 V1.2 第 8.2/8.3 节，精确计数不依赖日志采样，延迟使用固定 schema v1 的非累积微秒桶。

## 验收条件

| ID | 契约 |
|---|---|
| M01 | 严格 UTC 秒时间、非负整数微秒/bytes/计数；固定 v1 桶边界及 overflow，单条完成只进入一个桶 |
| M02 | 按 operation/protocol/metric kind/status 分组，scheduled、sent、dropped 与 completed/success/failed/timeout 分开计数；跨秒不强行要求同秒守恒 |
| M03 | flush 封窗后拒绝晚到事件；每个 batch 使用 run/shard/attempt/sequence 稳定键，发送重试保持同一内容与序号 |
| M04 | 聚合先按 batch 键去重，再求和；不同内容同键拒绝；乱序可恢复，缺序号或上游 incomplete 标记使报告 incomplete |
| M05 | ART 只用 duration_sum_us/duration_count；分位数从合并桶估算，给出桶区间，overflow 不伪造上界；不得平均 Worker P99 |
| M06 | 空窗口可发 heartbeat/watermark；多个 shard 取保守最小 watermark；不把缺失指标默认为 0 或完整 |

本轮不承诺固定 1 秒引擎原生上报、全局请求/事务关联、pending 归因、跨进程时钟同步、CH 写入去重或 P17/P18 的性能验收。它为后续引擎 SDK、Runner spool 与 ingest 提供接口和测试基线。
