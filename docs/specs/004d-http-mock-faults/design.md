# S004-D 设计

Go Mock 为每个 namespace 保存一份冻结的 `Faults`、`/v1/echo` 请求的序号、限流窗口和计数 `Counts`。`plan` 在锁内为每个 echo 请求决定结果并立即累计 faults：序号命中断连、超时或错误的间隔，或当秒已达到限流配额时，返回对应的故障；否则返回正常应答。配置的延迟覆盖请求自身的延迟。

被回应的请求经 `respond` 写出：它先按状态码累计 statuses，状态码不低于 400 时同时累计 failed，然后才写应答，因此计数不依赖写入是否成功。断连故障劫持连接后直接关闭，不写任何状态行；超时故障只等待请求上下文结束，上限 10 秒。received 在请求体读完后递增，completed 由处理器的延迟调用递增。限流窗口取自可替换的时钟 `now`，测试固定该时钟，避免秒边界落入用例。

`/__admin/config` 复用 `/__admin/expect` 的读取方式：限制 2048 字节、拒绝未知字段，并逐项检查取值范围。namespace 已有业务请求时返回 409，否则写入配置。`/v1/fail`、`/v1/slow` 和 `/v1/verify` 不参与故障决策，但仍计入 received、completed 和 statuses。

`HttpFaults` 是严格的 pydantic 模型，字段与 Go 的 `Faults` 一一对应，默认全部为零。`LoadSpec` 新增 `faults` 和 `method`；`faults.close_every` 大于零而 `method` 不是 POST 时拒绝配置。

k6 脚本按 `method` 选择 `http.get` 或带固定请求体的 `http.post`。每个请求除发起点和完成点外，再写一个 `pts_http_result` 计数点，标签 `result` 是应答的状态码（`status:200`），或没有应答时 k6 的错误码（`error:1050`）。k6 的 `handleSummary` 只能看到注册过的子指标，看不到按标签动态产生的子指标，所以结果分布只能来自样本文件；它的一致性依据是结果点总数等于完成点数，而请求数、失败数和迭代数仍以引擎摘要为准。

`judge_load` 从结果分布得出客户端的状态码分布、超时数（错误码 1050）和断连数（其他错误码）。Mock 的 failed 只统计被回应的错误，因此与引擎计数核对时用引擎的 failed 减去超时数和断连数。配置了延迟时，按原始耗时排序取中位数与延迟比较，避免分桶影响结论。

`scripts/engine-load-p07.py` 的每次运行先向 Mock 写入配置，再启动 k6。读取 Mock 计数前等待 completed 等于 received，确保超时故障的处理器都已结束。判定时按序号计算断连、超时和错误的预期次数，按间隔的最小公倍数扣除被高优先级故障占用的请求。限流依赖 Mock 的时钟，只允许实际限流的请求抵消序号错误。未配置故障却收到错误、超时或断连时，即使双方计数相同，判定也为 FAIL。
