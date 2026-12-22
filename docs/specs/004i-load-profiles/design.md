# S004-I 设计

`LoadSpec` 用 `profile` 选择负载模式。`stages` 模式的 `stages` 是 (速率, 保持秒数) 的序列，`ramp_seconds` 是每级升上来的时间；`spike` 模式的五个字段描述基线、峰顶、峰顶时长、周期和次数，`baseline_hold` 由它们算出：周期减去峰顶时长和两次升降。`levels` 把两种模式统一成 k6 的阶段列表，即 (目标速率, 秒数) 的序列：阶梯的每一级是一段升降和一段保持，突发的每个周期是一段升、一段峰顶、一段降和一段基线。

校验分三类：形状（层级数量、速率递增、峰顶高于基线）、时长（保持下限、总时长不超过 120 秒）和一致性（`rate_rps` 等于峰值，`duration_seconds` 等于各阶段之和）。`duration_seconds` 由一个 before 校验器从模式推出，调用方不必自己计算。

`compile_load` 对两种模式生成 `ramping-arrival-rate` 执行器：`startRate` 是第一级的速率或基线速率，`stages` 数组由 `levels` 逐项写出。VU 的预分配不变，由调用方按峰值速率设置。

`profile_windows` 给出每一级的测量窗口，以第一个请求的时刻为原点、以整秒计。窗口从该级达到后再过 settle 时间开始：升降是线性的，达到后的第一秒仍混有上升过程中的请求；窗口到该级结束为止。突发的峰顶只有几秒，settle 取 1 秒；阶梯的保持较长，settle 取 2 秒。

`collect_load_metrics` 把每个请求的开始时间按时间顺序存入 `LoadRun.start_times`。`judge_load` 对每个窗口用二分查找数出落在其中的开始时间，除以窗口时长得到实测速率；所有窗口的偏差都不超过 5% 才通过。固定速率的判定不变，仍用按秒批次的稳态窗口。

`scripts/engine-load-p07.py` 的 `CONFIGS` 允许一个可选的第八个元素，承载 `LoadSpec` 其余的字段；阶梯和突发两个配置由此加入。运行记录带 `profile`，控制台逐个窗口打印实测速率。
