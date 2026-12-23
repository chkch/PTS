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

## M02 上传进程与补传完成

pts-runner可配置telemetry_endpoint和telemetry_server_name，管理独立固定Python上传器，复用同一节点mTLS身份和既有SQLite ACK契约；上传器故障有界退避，Runner关闭时限时收尾子进程，网络上传不参与目标工作负载TTL。未配置endpoint时仍只持久保存队列，不声称上传成功。新增server-name仅供运维指定期望证书名称，TLS验证和双向认证均保留。

uploader-process.log：真实生产CLI、PG、mTLS Telemetry Gateway、CH25.8.1.5101验证1例通过（10.15s）：端点离线期间保留预先密封队列，CLI停止/同root重启后补传；同步ACK后队列清零；再次投递相同key/内容产生2条物理记录但报告逻辑计数仍为2个请求。该测试使用预密封批次验证上传生命周期，不是实际HTTP发流E2E；真实发流及密封在M01，完整贯通留给J04。首次注册等待和一次测试import错误的失败日志保留，修复测试代码后仅重试该例，不作为产品通过证据。

直接消费方的有界退避/同批重试单例通过，Go CLI配置竞态回归通过（12项含子例）。Ruff148文件通过。ClickHouse CI现为该真实集成安装既有锁定Go版本并运行新用例；其余纯Pythonjob在缺真实服务时明确跳过。未重复全量。M03结果判定及M04正式Secret仍待交付，公开任务result仍pending。
