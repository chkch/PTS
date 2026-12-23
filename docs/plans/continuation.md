# 持久接续摘要

用户要求连续推进全部交付任务，任务结束保存压缩摘要后直接下一项，无需再问“继续”。仅任务增量测试，多任务后扩大相关回归，不反复全量。只有单云机，同机可测则执行，指定硬件/集群跳过且不计PASS。目标chkch/PTS main，不强推。不向真实用户目标压测，仅自建回环Mock。当前无主动对话压缩工具，本文件作为压缩接续点。

状态以delivery-readiness.md为准：D01/02/03/05/06/07完成（D07本地Bearer身份），D04部分验证失败不可认证；D08 J01/J02、J03 M01/M02已完成，M03可信结果、M04正式Secret、J04整链测试未完成；D09及之后继续原顺序。不能声称全部交付。

main提交：D07 c6976e5；J01 4049858；J02 98cad03；M01 15a1868。M02当前代码已验证待本轮同步，实际HEAD优先。J01公开API已发布任务PUT/GET，以服务端placement固定节点/资源/TTL/最多20行，PG原子固定计划/参数行段/资源/Outbox，result当前仍pending。J02独立Go FollowPublishedPreparedPlans及pts-runner启动入口，Gateway published_job_nodes/--published-http-nodes显式证书节点启用，旧模式继续拒绝发布任务；cap4沿用，无RPC字段改动。逐连接原审批/身份/租约及固定数字端点、持久claim、独立Supervisor硬TTL保留。

M01：runner/plan_metrics.go采集真实WroteRequest、完整响应（最多1MiB+1，超过1MiB失败）、超时/正文计数；无URL/Header/正文/错误文本入样本。formal_worker.go私有sample IPC最多20条，父进程固定Python native_metrics.py复核完整命令摘要/行段/唯一性/UTC/计数后用Recorder和RunnerSpool密封v2。生产CLI固定root/metrics.sqlite；旧库通过PTS_RUNNER_METRICS_DB选择启用。早停/空任务保守incomplete，完整完成需全行真实成功。发流已结束后的本地密封另限3秒；密封失败不报告正常完成。尚未正式接Secret。

M02：pts-runner新可选telemetry_endpoint/telemetry_server_name配置；telemetry.go管理固定Python -I -m pts_platform.telemetry_uploader子进程，复用同root队列/mTLS证书，子进程退出250ms→5s退避，关闭SIGTERM+3s WaitDelay。上传网络不参与目标TTL；无端点只保存队列。Python uploader新增运维期望server-name，TLS验证保留。CH同步ACK前不删本地批次，重启原key补传。新test_runner_telemetry_process.py用预密封批次验证上传生命周期，不是HTTP E2E。

测试证据在.local/delivery/d07、d08、d08-j02、d08-j03；报告docs/poc/D07-access-validation.md、D08-jobs-validation.md、D08-runner-validation.md、D08-metrics-validation.md。复用结果不重跑：D07 47新例；J01 17新例，批次270通过，工具链20跳过随后14+6全补过；Go隔离25含子例。J02 5新真实部署例、CLI12含子例、旧Gateway45通过。M01 Python15新例、Go race5子例、真实完整/撤权2例，旧Spool14和Native生命周期/失败/截止/撤权4通过。M02真实PG/CH/mTLS/CLI重启补传及去重1例10.15s通过，旧retry单例及CLI race12含子例通过，Ruff148通过。M03完成后扩大指标批次，当前无需全量/浏览器/压测重跑。

测试修复已记录：共享PG fixture给DSN标随机application_name，等待自有会话drain后DROP schema，避免gRPC handler尾部查询与DDL死锁；缺PG在fixture中skip，不能仅靠定义模块的pytestmark。负向/上传测试必须等SQL runner_registrations记录，不能直接用要求已注册的reconcile_runner作初始等待。初轮失败日志保留，已修复后仅重试失败选择器。不要复用该等待错误。

环境：/workspace/PTS，uv locked/.venv。Go1.27.5已从官方releases.json核验SHA，路径/workspace/scratch/go-sdk/go/bin/go；/usr/bin/go不是编译器。Docker明确unix:///var/run/docker.sock。自有PG17.12容器pts-d07-postgres，回环55437，fixture DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每例随机schema。结束交付停止该任务容器即可清除包括初次失败的test schema，不碰其他服务。

CH容器25.8.1.5101在vfs层解包时磁盘不足，未清理全局Docker数据；已改相同官方独立binary，tgz+发布sha512匹配，实际SELECT version通过。/workspace/scratch/clickhouse/clickhouse，完整配置/workspace/scratch/clickhouse/runtime/config.xml，PID以.local/delivery/d08-j03/services.json为准。HTTP18123/TCP19000，测试DSN http://pts:pts_test@127.0.0.1:18123/default，1.5GiB内存/小线程池/2MiB日志轮换。每例独立DB并DROP SYNC。磁盘仅约570MiB可用，不拉大镜像；只删过已核验解包的Go/CH下载包。结束正常停止自有CH进程，重启需等data/status锁正常释放，不删锁。旧D06及以前scratch证据包不在当前重建目录，不伪称可下载。

下一项M03（尚未写代码）：
- HttpRunService抽取PG _row，读取resource_leases、dataset_execution_plans和dataset_allocations的原行段/read_policy、dataset_exhaustion；保持原project/run/http/attempt1隔离。注入运行配置CH reporter，不向客户端提供DSN。新增本项目读角色GET /runs/{id}/result；未知404/越权403/依赖故障固定503，不把查询失败当空指标。
- PASS必须PG stopped且dataset_exhaustion符合原policy、CH无冲突/v2完整、producer精确http/1、scheduled/sent/completed/success均expected rows、failed/dropped为0。active=PENDING；超时未确认停流、缺指标/计数/完成证据=INCONCLUSIVE；真实已知失败不得PASS。只ACK/stopped不成功。
- PUT的PG接受不得依赖CH查询成功。可让GET状态在closed且配置reporter时展示实际结果，单独/result提供脱敏统计；无reporter旧测试模式仍pending。聚合复用TelemetryIngest.report(scope workload=http, expected_producers={(http,1)})，不自行重复实现去重/分位桶。
- M03后扩大M01–03指标消费方回归；再M04正式Secret接入，不能只取消Native禁止Secret规则，必须绑定原node/command/fence与当前PG身份/审批；最后J04实际CLI/Worker/Gateway/Mock/PG/CH闭环及故障测试。

J04 DNS已实际验证127.0.0.1.nip.io仅解析127.0.0.1，可用于实际CLI对本机Mock，照常固定origin/IP/端口和逐连接检查，不改宿主hosts/DNS，不请求外部HTTP目标。J02测试只用Go内部已有lookup钩子，不能把它说成完整CLI发流已过。

发布：CLI历史push403，连接器create_tree/create_commit/update_ref可写。stage仅验证改动；--cached --no-renames构entries（删除sha:null）；tree必须等git write-tree；基于main当前SHA commit，update_ref expected_sha且force:false。大JSON写.local/.../publish.json，用exec_command每9000字符JSON切片在functions.exec内Promise.allSettled拼接，不向模型打印正文。发布后fetch核对index==origin/main再reset --soft，禁止硬重置/强推。CI实际查询最新SHA，前提交失效结果不要反复重跑；D06两个workflow已success，J02 Foundation此前进行中、CH成功。
