# P04 Go Native 参数执行准备

- Go Runner 在现有 mTLS 参数命令处理函数中使用同一个 `DatasetPreparer`。准备成功后，调用方可从返回的 Reader 逐行取值，然后按现有流协议确认命令。
- Runner 本地受信任的 Python 子进程使用 PostgreSQL 版本存储，通过项目、数据集、版本及两个摘要解析固定文件。复用既有 CSV/JSONL 校验和取行算法，只把分配区间的行传给 Go。随机种子沿用 Python 任意精度整数和现有顺序。
- Go 校验返回行号完整、唯一且在区间内。每个 Reader 只消费一次各行，并返回 `stop_run` 或 `stop_chain` 耗尽动作。JSON 值保留整数精度。
- 同进程重放同一命令保留 Reader 和游标。拒绝变更租约身份、参数输入或倒退的续租。准备和取行都拒绝超过截止时间的租约。准备失败不缓存成功状态。
- 进程退出时丢失本地游标。[受监督的 Native 参数工作负载](../p04-native-dataset-workload/spec.md)使用节点执行目录隔离重启前的租约。

## 配置

Runner 主机安装同版本的 `pts-platform`，向 `NewDatasetPreparer` 传入该 Python 解释器的绝对路径。通过 Runner 环境中的 `PTS_RUNNER_DATASET_DSN` 配置只读 PostgreSQL 凭据，数据库须已应用现有迁移。将同一个 preparer 用于该批执行的各次 `FollowDatasetCommands` 调用。处理函数调用 `Prepare(ctx, command)`，成功后把返回的 Reader 交给执行准备方。行数据经本地管道传递，运行日志只报告准备失败的通用错误。
