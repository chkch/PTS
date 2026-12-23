# 持久接续摘要

用户授权：连续执行交付计划，每个任务结束保存压缩摘要并直接进入下一任务；不等待用户“继续”。任务内仅增量测试，多任务后扩大相关回归。只有一台云机，同机可测则执行，其他硬件/集群跳过且不计PASS。同步chkch/PTS main，不强推。系统无主动对话压缩工具，使用此持久摘要接续。

状态：D01/02/03/05/06/07完成（D07本地Bearer身份模式），D04部分测试失败/不可认证；D08 J01/J02完成，J03指标/结果、J04同机闭环未完成，D09及之后均按delivery-readiness.md继续。禁止宣称全量交付。

main已有D07 c6976e5、J01 4049858、J02 98cad03。J03 M01现已实现并通过增量，接着M02，不重跑前批测试。J01：jobs.py为公开已发布任务PUT/GET，server placement固定节点资源/TTL/最多20行；PG原子资源/固定数据行段/计划/Outbox；任务查询result仍pending；ACK、stopped均不等于成功。J02新增runner/cmd/pts-runner、Go FollowPublishedPreparedPlans、Gateway published_job_nodes/--published-http-nodes，与旧test_nodes隔离，旧FollowPreparedPlans仍拒绝生产发布请求。沿用cap4，无RPC字段改变。有限GET/POST、无Secret/高级鉴权，精确origin/数字IP端口、逐连接授权、持久claim、监督硬TTL和停流对账保留。Make runner-build构建3个二进制。部署docs/operations/native-runner.md。

验证：D07新增47例通过。J01新增17例，相关批次270通过，原20个Go缺工具跳过随后全部补过（14+6），Go发布隔离25含子例通过。J02新增真实PG/Go部署5例通过（两行请求、逐连接撤权、默认/其他节点不发流、实际CLI注册/SIGTERM），Go CLI12含子例通过，旧Python投递/连接授权45通过，旧Go发布收据及隔离回归通过。仅增量，未全量Go/负载/浏览器重复。Ruff145文件与3二进制构建通过。详细原始日志.local/delivery/d07、d08、d08-j02/；报告docs/poc/D07-access-validation.md、D08-jobs-validation.md、D08-runner-validation.md。

测试修复：负向部署初轮在尚未注册时调用要求注册的API失败，改DB注册条件后仅重试2例通过。CLI行为初轮通过但teardown schema死锁；共享runtime_access.deployment fixture给所有DSN加随机application_name并等待自有会话退出后DROP，单例重试通过。共享fixture不能仅靠模块pytestmark跳过PG，现未配置PG时在fixture中skip。默认job验证2跳过，不计PASS；真实PG job执行新文件。保留初轮日志。J01旧commit默认CI可能因该fixture缺PG失败，J02修复后关注最新提交，不反复重跑旧workflow。

环境：/workspace/PTS，uv locked已安装。Docker --host=unix:///var/run/docker.sock；自建临时pts-d07-postgres为17.12，127.0.0.1:55437，测试DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每例随机schema。交付后停止本任务容器清理数据库，包括初次失败留下的test schema，不碰其他服务。Go1.27.5已从官方releases.json SHA验证安装/workspace/scratch/go-sdk/go/bin/go；/usr/bin/go实际不是编译器。Python .venv/bin/python。云目录先前重建，旧D06及更早scratch证据包不在此目录，不伪称可下载。D06远端两个workflow均成功；新commit CI需实际查询。

J03实现建议（尚未写代码，不是已验证结果）：
1. 真实Go Supervisor worker执行请求处在runner/plan_workload.go executePreparedPlan，父子私有socket在formal_worker.go（workerRequest operation authorize/lookup、workerReply）。可扩展sample事件采集真实耗时/发送/结果，只保存数字状态无URL/正文/Header。必须区分未发出和已发出，网络失败/超时不伪造样本。
2. 父Runner在监督完成后将样本交给可信Python新适配器，复用metrics.Recorder与RunnerSpool密封v2 batch；workload_id固定http，project/run/shard/attempt来自完整命令，引用/摘要继续验证。spool提交先于宣称完成；中断/丢样标incomplete，claim防重发。上传复用telemetry_uploader/TelemetryUpload mTLS证书节点授权+CH同步ACK，保留离线补传。
3. 公共结果用PG lease状态+dataset_exhaustion证明正常完成，及CH逻辑批次去重、期待producer、expected rows/完整性联合判定；仅stopped/ACK不能成功。依赖异常503，缺指标/缺停流INCONCLUSIVE或pending，不当PASS。运行精确范围和冻结计划摘要继续项目隔离。
4. J04以实际CLI/Outbox/Gateway/Mock/PG/CH同机验证整闭环及断线/重启/撤权，不修改宿主DNS。J02执行测试使用Go内部已有lookup钩子；实际CLI仅验证注册/退出，不能把该测试说成CLI完整发流已过。
5. D07 SecretProvider已绑定完整计划并重查身份/PG审批，但Native正式入口仍拒绝Secret；需在D08后续子切片明确接入，禁止仅放宽验证。解决后才能声明D08完整。

Git发布：CLI push历史403，连接器create_tree/create_commit/update_ref可写。先git add已验证范围，diff --cached --no-renames生成entries（删除sha:null），返回tree必须等于git write-tree，commit基于当前main，update_ref expected_sha且force:false。大JSON写.local/.../publish.json，用exec_command逐9000字符JSON切片在functions.exec内拼接，不把大正文输出到模型；Promise.allSettled检查所有片段。发布后git fetch，确认index与origin/main一致，再reset --soft origin/main（不硬重置）。

M01最新事实：native_metrics.py/plan_metrics.go新增真实body有界读取、WroteRequest观察、私有sample IPC、v2 batch密封到Runner root/metrics.sqlite；CLI自动设置PTS_RUNNER_METRICS_DB，旧库未设置不持久。15新Python、Go race 5子例、真实完整/撤权2新例通过；Spool14旧例及Native生命周期/失败/截止/撤权4旧例通过。尚未上传，不提供成功结果。详见D08-metrics-validation.md和.local/delivery/d08-j03。新helper用-I固定模块，512KiB输入/20行上限，完整命令校验、样本行段/唯一/UTC/计数、完整完成全成功；早停incomplete。父进程停止发流后密封单独3s上限，失败不宣称本地正常完成。

ClickHouse环境更新：Docker拉取因vfs层空间不足失败，未清理全局Docker存储。已用官方tgz+其sha512匹配的25.8.1.5101单二进制（690335360字节），在/workspace/scratch/clickhouse/clickhouse；运行配置/runtime下（完整路径/workspace/scratch/clickhouse/runtime/config.xml），由本任务自启PID在.local/delivery/d08-j03/services.json。实际HTTP18123 SELECT version成功，TCP19000，内存限1.5GiB/小线程池/2MiB日志轮换。M02/M03可用测试DSN http://pts:pts_test@127.0.0.1:18123/default，需每例独立DB并清理。磁盘仅约662MiB可用，不再拉大镜像。Go tar已在SHA验证并提取后移除，SDK与验证元数据保留。交付结束正常停止自有CH进程，先等待data/status锁释放再重新启动，勿删除锁。

下一步M02建议：Go pts-runner新增可选telemetry_endpoint配置并管理现有Python telemetry_uploader子进程（不让网络上传阻塞目标停流），复用root metrics.sqlite/mTLS证书/ACK；现有上传CLI缺server-name覆写，若连接回环IP且证书SAN=localhost需显式受信server name选项，不能关TLS。断线队列保持并在恢复后重放原key。M03公共结果需PG正常dataset_exhaustion和CH完整匹配expected rows/producer，不能单靠ACK、stopped或counter0判PASS。M04正式Secret仍需绑定原node/command/fence的PG复检；不能只取消Native现有禁止Secret规则。M01代码尚待本次同步，以实际git HEAD为准。
