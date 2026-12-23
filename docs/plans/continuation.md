# 持久接续摘要

用户要求连续推进全部交付任务，任务结束保存压缩摘要后直接下一项，无需再问“继续”。仅任务增量测试，多任务后扩大相关回归，不反复全量。只有单云机，同机可测则执行，指定硬件/集群跳过且不计PASS。目标chkch/PTS main，不强推。不向真实用户目标压测，仅自建回环Mock。当前无主动对话压缩工具，本文件作为压缩接续点。

状态以delivery-readiness.md为准：D01/02/03/05/06/07完成（D07本地Bearer身份），D04部分验证失败不可认证；D08 J01/J02、J03 M01/M02已完成，M03可信结果、M04正式Secret、J04整链测试未完成；D09及之后继续原顺序。不能声称全部交付。

main提交：D07 c6976e5；J01 4049858；J02 98cad03；M01 15a1868。M02已同步main f57e1c1，M03在delivery/d08-completion保存后继续M04；完整D08后一次快进main以减少重复全套CI，实际HEAD优先。J01公开API已发布任务PUT/GET，以服务端placement固定节点/资源/TTL/最多20行，PG原子固定计划/参数行段/资源/Outbox，result当前仍pending。J02独立Go FollowPublishedPreparedPlans及pts-runner启动入口，Gateway published_job_nodes/--published-http-nodes显式证书节点启用，旧模式继续拒绝发布任务；cap4沿用，无RPC字段改动。逐连接原审批/身份/租约及固定数字端点、持久claim、独立Supervisor硬TTL保留。

M01：runner/plan_metrics.go采集真实WroteRequest、完整响应（最多1MiB+1，超过1MiB失败）、超时/正文计数；无URL/Header/正文/错误文本入样本。formal_worker.go私有sample IPC最多20条，父进程固定Python native_metrics.py复核完整命令摘要/行段/唯一性/UTC/计数后用Recorder和RunnerSpool密封v2。生产CLI固定root/metrics.sqlite；旧库通过PTS_RUNNER_METRICS_DB选择启用。早停/空任务保守incomplete，完整完成需全行真实成功。发流已结束后的本地密封另限3秒；密封失败不报告正常完成。尚未正式接Secret。

M02：pts-runner新可选telemetry_endpoint/telemetry_server_name配置；telemetry.go管理固定Python -I -m pts_platform.telemetry_uploader子进程，复用同root队列/mTLS证书，子进程退出250ms→5s退避，关闭SIGTERM+3s WaitDelay。上传网络不参与目标TTL；无端点只保存队列。Python uploader新增运维期望server-name，TLS验证保留。CH同步ACK前不删本地批次，重启原key补传。新test_runner_telemetry_process.py用预密封批次验证上传生命周期，不是HTTP E2E。

测试证据在.local/delivery/d07、d08、d08-j02、d08-j03；报告docs/poc/D07-access-validation.md、D08-jobs-validation.md、D08-runner-validation.md、D08-metrics-validation.md。复用结果不重跑：D07 47新例；J01 17新例，批次270通过，工具链20跳过随后14+6全补过；Go隔离25含子例。J02 5新真实部署例、CLI12含子例、旧Gateway45通过。M01 Python15新例、Go race5子例、真实完整/撤权2例，旧Spool14和Native生命周期/失败/截止/撤权4通过。M02真实PG/CH/mTLS/CLI重启补传及去重1例10.15s通过，旧retry单例及CLI race12含子例通过，Ruff148通过。M03完成后扩大指标批次，当前无需全量/浏览器/压测重跑。

测试修复已记录：共享PG fixture给DSN标随机application_name，等待自有会话drain后DROP schema，避免gRPC handler尾部查询与DDL死锁；缺PG在fixture中skip，不能仅靠定义模块的pytestmark。负向/上传测试必须等SQL runner_registrations记录，不能直接用要求已注册的reconcile_runner作初始等待。初轮失败日志保留，已修复后仅重试失败选择器。不要复用该等待错误。

环境：/workspace/PTS，uv locked/.venv。Go1.27.5已从官方releases.json核验SHA，路径/workspace/scratch/go-sdk/go/bin/go；/usr/bin/go不是编译器。Docker明确unix:///var/run/docker.sock。自有PG17.12容器pts-d07-postgres，回环55437，fixture DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每例随机schema。结束交付停止该任务容器即可清除包括初次失败的test schema，不碰其他服务。

CH容器25.8.1.5101在vfs层解包时磁盘不足，未清理全局Docker数据；已改相同官方独立binary，tgz+发布sha512匹配，实际SELECT version通过。/workspace/scratch/clickhouse/clickhouse，完整配置/workspace/scratch/clickhouse/runtime/config.xml，PID以.local/delivery/d08-j03/services.json为准。HTTP18123/TCP19000，测试DSN http://pts:pts_test@127.0.0.1:18123/default，1.5GiB内存/小线程池/2MiB日志轮换。每例独立DB并DROP SYNC。磁盘仅约570MiB可用，不拉大镜像；只删过已核验解包的Go/CH下载包。结束正常停止自有CH进程，重启需等data/status锁正常释放，不删锁。旧D06及以前scratch证据包不在当前重建目录，不伪称可下载。

M03已完成：job_results.py判定执行结果；jobs.py统一_row、3秒元信息读超时，核对原发布计划/摘要/参数ref/read_policy，配置CH reporter；runtime工厂注入原TelemetryIngest.report，control_plane挂GET /runs/{id}/result及app.state.run_service。PUT不查CH，活跃GET只读PG，终态GET可展示判定；旧无reporter工厂仍pending。PASS需stopped+正常耗尽+原http/1 producer+v2完整计数/行数一致；active PENDING，证据缺失INCONCLUSIVE，真实失败FAIL，依赖/损坏固定503。PASS非性能SLO/不可变报告，D12/13仍待实现。

M03测试：15 unit、13真实PG/CH/runtime结果契约通过，增强接受新任务不依赖CH后单例2.52s通过；新增PG锁超时/恢复1例5.19s。29新保留例。多个切片后扩大149相关例全通过（65.64s），之后只跑锁超时增量。Ruff151通过。证据结果为实际查询合成完成记录的契约测试，不冒充真正CLI端到端；J04还需真实全链。

M04最新完成：新增cap5+ResolveRuntimeSecrets RPC，原14消息/3枚举原值/5方法不变（proto-compat.json）。Secret只在Gateway私有存储，Runner不加控制面PG权限、不读Secret文件；服务器recheck_staged_plan_context在同锁事务返回原actor+固定命令，复核证书节点、command/fence/digest、当前身份/角色/审批/有效租约/固定发布/精确refs，再Provider.bind解析。平台placement.secret_execution且configure_secrets(provider)才允许预留，缺值权限403/不支持422且不新增资源。Gateway --runtime-secret-nodes必须subset --published-http-nodes且有PTS_SECRETS_FILE；Runner runtime_secrets=true用独立方法/readycap5；默认方法继续拒绝。

Python native_plan --defer-runtime-secrets只输出固定占位符和secret_headers元信息，不含值；Go Row.Do每请求在私有worker socket向父Runner取值，父经mTLS RPC解析，校验响应集合/长度/头合法后注入克隆请求，随后原连接授权；原准备请求仍是占位符，缺解析器不发流。原指标只收数值，_validated_plan(secret_refs=True)在密封时验证引用而不解析值。最多64refs/128敏感头/int64正版本/8192字节单值，protobuf ByteSize保持16KiB控制上限。旧测试发布节点保持旧受控交付/默认拒绝，生产节点cap不足则不投递。

M04证据.local/delivery/d08-secret与docs/poc/D08-secret-validation.md：RPC17例分2+15通过；API默认/缺值不新增资源1例；真实CLI正常2请求、首响应后移除Secret仅1请求、无cap零流量3例均通过；新capability5例+旧密封/secret/store消费共46通过，Go race2顶层6子例通过；旧发布secret拒绝+普通渲染2例通过。26新Python保留例。曾有一次CLI fixture导入os遗漏，修复后只重试失败选择器，失败日志保留。Ruff153通过。M04本轮待保存到交付分支，actual HEAD优先；main仍f57e1c1。

下一项J04：真正独立API/审批CLI/Outbox Worker/Gateway/pts-runner/Telemetry Gateway/PG/CH/官方Go HTTP Mock完整同机闭环及恢复。用官方Mock /v1/verify 的namespace+固定wire digest确认流量；只连自建回环，域名127.0.0.1.nip.io已验证。真实HTTP上传PUT /api/v1/projects/p1/datasets/data/versions/1，text/csv与x-dataset-columns JSON数组；发布GET /apis/{id}/versions/{v}/publication/snapshot?content_sha256获取固定快照；构造完整PublishedDatasetExecutionPlan给运维pts-platform approvals CLI。不要在测试里直接写完成/指标冒充E2E。

建议J04正常+遥测离线/同root重启恢复两例：新随机PG schema/CH DB（可复用deployment但API资产需走HTTP），migrate CLI初始化CH，API serve真实端口和/health/ready；预置h/n资源预算；Worker/gateway节点/私有Secret配置；Runner只给固定数据读取DSN，最好新只SELECT parameter_dataset_versions的reader角色证明不需控制面PG权限；新runtime_secrets=true+mTLS端点。Mock收到两个正确请求、PG正常停流/耗尽、spool ACK清理、CH report完整且public /result PASS。离线上传时结果不得PASS；关闭Runner后保持执行目录/queue并重启，恢复Telemetry Gateway后原批次补传，不再次向Mock发流，最终PASS。扫描所有服务日志、PG计划/审计及spool无瞬时Secret值。初次Token/PKI均测试自有，不含用户凭据。完成J04后扩大D08相关范围、构建wheel/二进制、证据包，快进main f57e1c1→交付分支并观察最终CI，再按D09继续，无需用户确认。

J04 DNS已实际验证127.0.0.1.nip.io仅解析127.0.0.1，可用于实际CLI对本机Mock，照常固定origin/IP/端口和逐连接检查，不改宿主hosts/DNS，不请求外部HTTP目标。J02测试只用Go内部已有lookup钩子，不能把它说成完整CLI发流已过。

发布：CLI历史push403，连接器create_tree/create_commit/update_ref可写。stage仅验证改动；--cached --no-renames构entries（删除sha:null）；tree必须等git write-tree；基于main当前SHA commit，update_ref expected_sha且force:false。大JSON写.local/.../publish.json，用exec_command每9000字符JSON切片在functions.exec内Promise.allSettled拼接，不向模型打印正文。发布后fetch核对index==origin/main再reset --soft，禁止硬重置/强推。CI实际查询最新SHA，前提交失效结果不要反复重跑；D06两个workflow已success，J02 Foundation此前进行中、CH成功。
