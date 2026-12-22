# S004-C：k6 固定到达率本机负载

依据 V1.2 第 16 章 W1–2 出口、19.2 本地安全配额、第 15 章 P07/P18 和 20.1 的 L02。范围是在受控 loopback Go Mock 的 `/v1/echo` 上，用真实 k6 的 constant-arrival-rate 执行器按固定到达率发流：每档运行一次，时长有界，记录实际 RPS、dropped、稳态偏差、Mock 计数、引擎进程资源和 schema v2 指标。

本切片只交付固定速率。阶梯、突发、长稳、在线调压、Locust、分布式、租约和正式 Runner 不在范围内；本机数字不是容量承诺。

## 验收契约

| ID | 条件 |
|---|---|
| F01 | `LoadSpec` 只接受 1–500 RPS、5–120 秒、短于总时长的预热、有界的 VU 数量和 loopback fixture URL。其他值在启动引擎前拒绝 |
| F02 | 编译产物只含一个 constant-arrival-rate 执行器。每条迭代写一个发起点和一个整数微秒的完成点，`handleSummary` 输出 requests、failed、dropped 和 iterations |
| F03 | 负载指标按秒封窗为 schema v2 批次：发起点计入 scheduled 和 sent，完成点计入 completed 及对应状态，`dropped_iterations` 的每个点累计到 scheduled 和 dropped。样本缺失、损坏、超限或与引擎摘要不一致时标记 incomplete |
| F04 | 稳态窗口从首个样本所在秒加预热秒数开始，到最后一个完整秒结束。实际 RPS 是窗口内 sent 的每秒均值，负载偏差为实际值与目标值之差的绝对值除以目标值 |
| F05 | dropped 为 0 且偏差不超过 5% 为 PASS；任一不满足为 FAIL。指标不完整、稳态窗口不足 10 秒或 Mock 计数与引擎计数相差超过 0.1% 为 INCONCLUSIVE |
| F06 | 真实 k6 在本机对 Mock 执行 100 和 500 RPS 各 30 秒，两档均为 PASS，并记录 CPU 时间、最大 RSS、Mock 计数和 P50/P95/P99 区间 |

Mock 和引擎都在本机回环上运行，Mock 的 received、completed 和 failed 是独立于引擎的计数依据。P18 的区间宽度按「不超过 5%，加至多 1 微秒」核对。
