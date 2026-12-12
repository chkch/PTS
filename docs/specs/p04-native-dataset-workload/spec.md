# P04 受监督的 Native 参数工作负载

- Runner 管理员选定本地可信可执行文件和参数。mTLS 参数预留命令只提供数据引用、分配区间、读取策略和租约。工作负载只在独立监督进程下启动。
- 工作负载从标准输入接收 UTF-8 NDJSON。首条为 `{"columns":["列名"]}`，随后每条为 `{"index":0,"values":["值"]}`，行号是文件中从零开始的原始索引，值按列顺序排列。最后一条为 `{"exhaustion":"stop_run"}` 或 `{"exhaustion":"stop_chain"}`，随后关闭标准输入。工作负载按顺序处理各行，遇到终止记录即停止发送请求。只有完整处理并成功退出才记录耗尽动作，供调用方决定停止范围。缺少终止记录的 EOF 表示输入中断。
- 监督进程按租约硬截止停止整个进程组。控制流断开不会停止已接受的工作负载。确认前重放沿用已启动的进程及输入游标。未确认命令重放时，只有现有监督进程确认后才延长本地截止时间。已确认命令的续租投递沿用现有控制面范围。
- 每个 fencing token 在 Runner 的专用执行根目录只允许创建一次工作目录。Runner 进程重启后须使用原目录，重放已经领取的 token 时拒绝再次启动，也不依据目录推断已停流。部署须保留尚未关闭租约的工作目录并隔离节点。可移植的跨进程消费恢复和整链调度不在本轮契约中。

## 接入

以节点专用执行根目录调用 `NewSupervised`。用本地 Python 解释器和 `PTS_RUNNER_DATASET_DSN` 配置 [参数准备器](../p04-native-dataset-preparation/spec.md#配置)，再把执行器、准备器和可信可执行文件传给 `NewDatasetWorkload`。重连时继续把同一个 `DatasetWorkload.Handle` 传给 `FollowDatasetCommands`。使用 `Executor.Wait` 读取终态与 `Status.DatasetExhaustion`。成功启动允许确认接收命令，停流确认仍由对账流程核验。Runner 和监督进程须成对构建。

## 验收

- 真实 PostgreSQL、mTLS Gateway、Go Runner、监督进程及本地 HTTP 目标组成端到端回归。目标收到的请求参数与固定旧版本的分配行一致。覆盖 ACK 前断线重放、耗尽动作、到期停流和原目录进程重启。
- 单机定向回归覆盖启动失败、非监督模式拒绝、未读完输入即退出及两种耗尽动作。
