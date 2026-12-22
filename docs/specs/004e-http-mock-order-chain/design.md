# S004-E 设计

Go HTTP Mock 的 `Faults` 新增 `BizErrorEvery`。每个 namespace 另有三份链路状态：登录签发的令牌、按订单号保存的撤销状态，以及下单尝试的次数，业务码故障按这个次数判定。

链路的四个端点由 `chainRoute` 按方法和路径识别，与 echo 一样先读完请求体、计入 received 和 completed，再由 `decide` 在锁内决定应答并累计 `Counts.Chain`：`received` 按步骤计数，`answered` 只计 HTTP 200 且业务码为 0 的应答，其余五种结局各自计数。令牌是 16 字节的随机数，用十六进制表示。登录先校验密码，之后三步先校验令牌，再查找订单。

`ChainSpec` 复用 smoke 夹具的回环规则校验 origin，其余字段与 `LoadSpec` 对应。模型拒绝只作用于 echo 端点的故障，避免配置了却不生效。

`compile_chain` 生成固定到达率的 k6 脚本。脚本里的 `call` 完成一步请求并写出三个带步骤标签的点：开始、完成和结果。完成点的 `outcome` 有四种：success、failed、timeout 和 biz_failed，其中 biz_failed 是 HTTP 200 但业务码非 0。只有 success 的返回值交给下一步，所以链路自然在第一个失败的步骤停止。每条链路另写一个开始点和一个带 outcome 的完成点，完成点的值是整条链路的耗时。

`collect_chain_metrics` 用两个 Recorder：请求按 S004-D 的方式进入每秒的 schema v2 批次，业务失败在指标契约里记为 failed，因为契约只区分 success、failed 和 timeout；链路作为 `transaction` 进入另一个 Recorder 的批次，登录时记为发出，最后一步结束时按 outcome 记为成功或失败。采集还按步骤汇总发送数、成功数、失败数、业务失败数、超时数和结果分布，并保留登录按秒的次数，用来计算稳态的链路速率。摘要一致性要求请求数等于 k6 的 `http_reqs`，登录数等于迭代数，每条链路都有开始点和结束点，每步的请求、完成和结果计数一致。被 k6 丢弃的迭代计入事务的调度和丢弃数，不生成业务请求。两个 Recorder 分别使用独立的 workload ID，采样缺失时两条流都保留不完整标记。

`judge_chain` 先以 Mock 的计数核对每一步的接收数和成功应答数。每一步的请求数须等于前一步的成功数，失败的链路数须等于各步骤失败数之和。业务失败、401 和 404 的计数也须与 Mock 逐一相同。脚本只允许在下单时出现配置的业务失败和凭据拒绝。错误登录、订单号错误、重复撤销及未配置的故障均判为 FAIL。最后检查 dropped 和按每秒链路数计算的稳态偏差。

`scripts/engine-load-p07.py` 在固定速率负载之后执行 `chain` 一组的两个配置：每秒 50 条链路的无故障运行，以及每第 4 次下单业务失败的运行，各 20 秒。链路运行的记录带每一步的计数和 P50、链路作为事务的计数和 Mock 的 `chain`。
