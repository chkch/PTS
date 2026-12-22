# S004-C 设计

`pts_platform.engines.load` 是纯 Python 的固定速率负载入口，沿用 S004 的可信本机脚本约定。

`LoadSpec` 是严格的 pydantic 模型：目标 URL 复用 `SmokeSpec` 的 loopback fixture 规则并限定 `/v1/echo`，速率不超过本地安全配额 500 RPS，时长 5–120 秒，预热短于总时长，预分配 VU 不超过最大 VU。`compile_load` 只把校验后的 URL 和整数写进 k6 脚本：一个 `constant-arrival-rate` 执行器，`systemTags` 置空，每条迭代写一个 `pts_http_start` 计数点和一个带状态标签的 `pts_http_complete` 耗时点（整数微秒），`handleSummary` 输出引擎自己的 requests、failed、dropped 和 iterations。

`collect_load_metrics` 流式读取引擎的 JSON 样本文件，只保留发起点、完成点和 `dropped_iterations` 点，校验时间、数值和状态后按时间排序。Recorder 每进入新的一秒就封窗上一秒，长时间运行不会写满窗口缓冲；被丢弃的迭代同时计入 scheduled 和 dropped。采集结果与引擎摘要逐项核对，任一计数不一致、样本缺失或损坏、超过大小或数量上限时，运行标记为 incomplete。

稳态窗口从首个样本所在秒加预热秒数开始，到最后一个完整秒结束；实际 RPS 取窗口内 sent 的每秒均值。`judge_load` 先要求指标完整、窗口不少于 10 秒，并以 Mock 的 received、completed、failed 为独立依据，与引擎计数相差超过 0.1% 判为 INCONCLUSIVE；随后 dropped 不为 0 或偏差超过 5% 判为 FAIL，否则为 PASS。

`run_load` 用现有的进程组监督运行 k6，输出 JSON 样本；进程超时上限因此从 30 秒提高到 180 秒，以覆盖最长 120 秒的阶段和 5 秒的优雅停止。引擎进程树的 CPU 时间和最大 RSS 取自操作系统的子进程资源统计。

`scripts/engine-load-p07.py` 按现有冒烟脚本的方式启动新的 loopback Go Mock，每档速率使用独立的 namespace，冻结 SLO 阈值 1 毫秒和 5 毫秒，核对判定、Mock 计数、阈值计数和分位区间后写出机器可读报告；任一项不通过则以非零状态退出。
