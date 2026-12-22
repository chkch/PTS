# S004-H 设计

Go HTTP Mock 的 `Faults` 新增 `BizErrorRateBp`。`failsByChance` 以 `(seed, 尝试序号)` 为种子生成一个 `[0, 1)` 的随机数，小于 `rate / 10000` 时这次下单返回业务码 1001；它与分布延迟使用同一种无状态取样，所以结果可复现，且不受请求到达顺序影响。`decide` 在每次下单尝试时同时检查按序号的故障和按概率的故障，两者命中任一即业务失败并计入 `BizError`。

平台的 `HttpFaults` 新增同名字段，范围是 0 到 10000 的整数，避免浮点配置。

`chain.py` 新增两个纯函数。`wilson_interval` 用 Wilson 得分区间估计失败概率，默认置信水平 99.9%；它不依赖任何第三方库，在失败数为 0 时也给出有限的上界。`conversion` 由按步骤的统计得到每一步进入的请求数、成功数和转化率。

`judge_chain` 先核对故障计数。只有通过鉴权并得到业务应答的订单才进入下单尝试总数。同时配置按序号和概率故障时，按序号强制失败的订单跳过了随机抽样，计算 Wilson 区间时从分子和分母同时扣除。没有随机样本时判定为 INCONCLUSIVE，概率落在区间之外时判定为 FAIL。各步骤转化率始终使用原始流量。

`scripts/engine-load-p07.py` 的链路一组增加 `order-chain-funnel`：每秒 50 条链路运行 20 秒，`biz_error_rate_bp` 为 2500，seed 为 7。运行记录新增 `funnel` 字段。
