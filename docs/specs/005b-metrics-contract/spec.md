# S005-B：统一指标 SDK 与聚合契约

范围是单进程、可验证的纯 Python 指标契约；不接入引擎 output、Runner 网络、spool 或 ClickHouse。依据 V1.2 第 8.2/8.3 节，精确计数不依赖日志采样。

V1.2 于 2026-12-15 修订（ADR 24）：延迟直方图的目标是 schema v2，并新增按 SLO 阈值的精确计数。M01–M06 最初按 schema v1 交付；M07–M10 于同日实现，Recorder 只写 schema v2，schema v1 只用于读取历史数据。

## 验收条件

| ID | 契约 | 状态 |
|---|---|---|
| M01 | 严格 UTC 秒时间、非负整数微秒/bytes/计数；桶边界及 overflow 由 `histogram_schema` 决定（v1 固定 22 桶，v2 为 237 桶），单条完成只进入一个桶 | 已交付（v1、v2） |
| M02 | 按 operation/protocol/metric kind/status 分组，scheduled、sent、dropped 与 completed/success/failed/timeout 分开计数；跨秒不强行要求同秒守恒 | 已交付 |
| M03 | flush 封窗后拒绝晚到事件；每个 batch 使用 run/shard/attempt/sequence 稳定键，发送重试保持同一内容与序号 | 已交付 |
| M04 | 聚合先按 batch 键去重，再求和；不同内容同键拒绝；乱序可恢复，缺序号或上游 incomplete 标记使报告 incomplete | 已交付 |
| M05 | ART 只用 duration_sum_us/duration_count；分位数从合并桶估算，给出桶区间，overflow 不伪造上界；不得平均 Worker P99 | 已交付（v1、v2） |
| M06 | 空窗口可发 heartbeat/watermark；多个 shard 取保守最小 watermark；不把缺失指标默认为 0 或完整 | 已交付 |
| M07 | schema v2：100 微秒至 10 秒为相对宽度不超过 5% 的对数桶，边界为 100 微秒乘以 1.05 的整数次幂并向上取整到微秒；另设下限以下桶和溢出桶。`histogram_schema=2`，单条完成只进入一个桶 | 已交付 |
| M08 | 每个 metric point 带 `slo_counts`：按执行快照冻结的 SLO 阈值列表的顺序，逐阈值累计耗时不超过该阈值的样本数；阈值列表为空时为空数组 | 已交付 |
| M09 | 门禁口径：绝对阈值按 `slo_counts` 求和后精确判定；其余指标按 v2 桶给出分位区间，区间相对宽度不超过 5%（溢出桶除外）；区间跨越限值时判定为 INCONCLUSIVE | 已交付 |
| M10 | 读取历史数据时按 `histogram_schema` 区分 v1 与 v2，不同 schema 的桶计数不合并；v1 数据只能按 v1 边界给出区间 | 已交付 |

M07 的边界按基线公式逐个向上取整，因此桶宽是 5% 加上不超过 1 微秒的取整余量：最宽的是 105→111 微秒桶（5.71%），下界不低于 1 毫秒的桶余量不超过 0.1 个百分点。P18 的区间宽度于 2026-12-15 确认按这一口径执行。边界共 236 个，末值为 9538615 微秒，超过它的样本进入溢出桶。

本轮不承诺固定 1 秒引擎原生上报、全局请求/事务关联、pending 归因、跨进程时钟同步、CH 写入去重或 P17/P18 的性能验收。它为后续引擎 SDK、Runner spool 与 ingest 提供接口和测试基线。

schema v2 的依赖同步：005d 与 005k 的上传校验、005e 的 spool 已由 schema v2 批次的回归覆盖（见[任务](tasks.md)）；005l 的 L05 和 005p 的 P05 分别在这两个切片内交付。
