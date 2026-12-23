# D08 J03 指标与结果增量记录

基线98cad03。J03拆为M01真实观察/密封、M02上传补传、M03可信结果、M04正式Secret接入；再执行J04整体同机验证。本文件只记录实际已验证切片，不代表D08完成。

## M01 真实请求观察和持久密封完成

Go在受监督子进程中按实际WroteRequest、完整响应读取和超时记录索引、UTC时间、耗时、结果及正文读写字节数；样本不包含URL、Header、正文或错误字符串。响应最多读取1MiB+1字节，超过1MiB标失败；读超时沿用快照与硬TTL。未写出完整请求的拒绝记为未发送，密封时计dropped，不伪造sent或耗时样本。

父进程通过既有私有socket接收最多20个观察，再由固定Python模块检查命令完整计划/摘要/行段和样本唯一性，复用Recorder生成v2单批并在SQLite持久提交。完整完成必须覆盖全部行且全部真实发送/成功，早停与空任务保守标incomplete。生产pts-runner固定将队列放到持久执行根目录metrics.sqlite；密封失败不保留正常完成标记。工作负载已停后本地密封另有3秒上限，不延长目标发流TTL。旧库消费者通过PTS_RUNNER_METRICS_DB显式启用。

增量证据：

- seal.log：14个Python新例通过（1.60s）；再以spool-consumers.log补空中断1新例及原Spool14例，15 passed（1.08s）。15个保留新例覆盖摘要/项目/行段/重复/缺失/UTC/未来/计数/额外字段、固定批次重试及无明文持久化。
- observe.log：Go竞态检测通过，5个请求观察子例及顶层共6项（1.189s，不含首次race编译）：响应头后延迟正文确实计入耗时、准入拒绝零请求、HTTP500、正文超时、响应上限。
- metrics-integration.log：真实PG/mTLS/监督Go→固定两行→SQLite batch，1 passed（19.71s含重新构建fixture）；两个请求的scheduled/sent/completed/success均2、schema v2、无不完整且没有origin进入队列。
- native-consumers.log：新增逐连接撤回的持久观察1例（2 scheduled/1 sent/1 completed/1 dropped且incomplete），并回归生命周期、工作负载失败、硬截止、步间撤权4例，共5 passed（21.43s）。

Ruff147文件及Go CLI编译通过。本切片未运行全量；M02/M03完成后再扩大指标消费方批次。当前结果API仍pending，尚未将队列自动上传或据此宣称任务成功。

## 后续验证环境

Docker版ClickHouse25.8.1.5101因当前7.9GiB文件系统空间不足而无法注册镜像层，未重试全盘清理，也未触碰其他容器。改用相同官方25.8.1.5101独立二进制：HTTPS包与其发布SHA-512匹配，实际SELECT version()通过。只提取单个普通binary，未使用包内脚本。独立配置绑定回环18123/19000、内存上限1.5GiB、小线程池和日志轮换。服务由本任务启动，留给M02/M03的真实上传及查询验证；当前不能将启动成功当作这些验证已通过。
