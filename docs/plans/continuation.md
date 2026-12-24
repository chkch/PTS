# 压缩接续摘要

用户要求自主连续执行所有交付任务，每任务结束保存压缩摘要并立即下一任务；仅任务增量测试，多任务后扩大相关回归。仅一台云机，同机可验证则做，指定硬件/独立主机/集群不足记 SKIPPED_ENV 不计通过。无主动上下文压缩工具，本文件用于接续。禁止向真实业务目标发流，仅本任务自建回环 Mock。用户已授权修复并同步 chkch/PTS main，不需重复确认。不创建子代理。

## 任务状态

以 delivery-readiness.md 的 25 包为准。D01/02/03/05/06/07/08 完成。D07 是本地 Bearer 身份模式，D08 是有限已发布 HTTP 单任务，并非完整产品。D04 部分失败：1k 明文三次通过；1k TLS CONNECT_RATE 失败；5k 首轮过、重复失败；1k/100msg/s 过；停止升档、无10k/100k/24h/独立主机/Mac M4认证。D09 开始，D10–24仍待实现，D25待环境。

D08 J01公开固定发布/参数预留，J02生产pts-runner；J03 M01真实请求观察与v2本地密封、M02mTLS上传/离线补传、M03PG+CH联合当前结果、M04逐请求Secret；J04独立进程整链已验证。详细设计/用例在 docs/specs/http-jobs/spec.md、docs/operations/native-runner.md、docs/poc/D08-*-validation.md，不需重复测试旧任务。

## Git / 发布

/workspace/PTS。当前 delivery/d08-completion；main f57e1c181ca3b5dc8b31d9c2bd613e932d751548（M02），交付分支 M03 730add0、M04 2aa6b2550aef93a7b3abc0547924f9d4b5990ea5。J04及渲染兼容修复待保存（实际HEAD优先）。完整D08只同步main一次以节省CI；保存J04后 expected_sha=main当前、force:false快进并观察实际CI，然后马上D09。

CLI push历史403，用GitHub连接器create_tree/create_commit/update_ref。git add验证改动；git diff --cached --no-renames --name-status -z生成tree_elements，删除sha:null，其他UTF8content。tree必须等git write-tree。JSON写.local/.../publish.json，在functions.exec内exec_command按9000字符JSON切片Promise.allSettled读取拼接，直接传connector，勿向模型输出大代码。更新ref带expected_sha、不强推。fetch后验证index==origin/branch，reset --soft同步。main最后先fetch排除上游变化。无PR不需创建附件。

## 本轮 J04 证据

新增 tests/integration/test_http_job_e2e.py 两例：实际API/审批CLI/Outbox Worker/控制Gateway/Telemetry Gateway/生产Go Runner/官方GoHTTPMock均独立进程，真实PG/CH。公开HTTP上传CSV/固定发布/快照/提交/结果；无合成完成或指标。安装wheel隔离解释器-I、仓库外cwd。Runner专用role只SELECT parameter_dataset_versions，读取resource_leases实际拒绝，Runner env无控制DSN/Secretfile；Secret逐请求由Gateway取。

正常1pass30.45s；遥测离线→队列1、INCONCLUSIVE→关Runner→同root重启+恢复遥测→ACK清队列、PASS1pass28.80s；Mock两次均摘要匹配且总数仍2，无重复发流。日志/命令/审计/CH/SQLite无合成Secret值。日志/脱敏结果.local/delivery/d08-e2e，报告docs/poc/D08-e2e-validation.md。

批次206 Python首次204pass/2fail120.19s，原因M04给旧渲染结果增加空secret_headers。已修复native_plan.render_plan仅defer_secrets模式输出该字段，直接消费方test_native_plan.py29pass1.24s，去重206均有通过结果。不要重跑204已过用例。Go race72含子例pass；3个子进程入口设计skip，发布回执初缺解释器跳过，补PTS_TEST_RECEIPT_PYTHON为wheel解释器后该组通过（计数见go-receipt.jsonl）。Ruff154格式/check/diff通过；uv build、三Runner二进制、HTTPMock构建通过。新E2E已挂ClickHouse CI。没有重跑密度/长稳/浏览器/全产品；旧Starlette httpx弃用警告非失败。

## 环境与命令

Python uv locked .venv，隔离wheel环境.local/d08-wheel，uv.lock哈希requirements在.local/delivery/d08-e2e。Go必须/workspace/scratch/go-sdk/go/bin/go（1.27.5，已核官方SHA）；/usr/bin/go是游戏，不能用。proto插件.local/proto-tools pinned protoc-gen-go1.36.10/grpc1.6.0，Python grpc_tools1.86/protoc35.1。

自有PG17.12容器pts-d07-postgres，docker --host=unix:///var/run/docker.sock，DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test。CH25.8.1.5101官方独立binary（下载SHA512已核）/workspace/scratch/clickhouse/clickhouse，config /workspace/scratch/clickhouse/runtime/config.xml，PID以.local/delivery/d08-j03/services.json为准；HTTP18123/TCP19000，测试DSN http://pts:pts_test@127.0.0.1:18123/default。每例独立schema/DB清理。磁盘仅约380MiB，勿拉大镜像/勿全局Docker prune；CH镜像曾vfs解包无空间失败，别重试。任务全部完成后只停自有PG容器/CH进程，CH正常等status锁释放、不删锁。目前D09还需复用，勿提前停。

127.0.0.1.nip.io已实际解析只回环，CLI真实目标只此域名+固定127.0.0.1端口；不改hosts/DNS。系统环境2CPU/8GiB并非容量测试机。根目录7.9GiB。二进制.local/bin（3Runner+HTTPMock）约53MiB，证据包可压缩。旧D06及以前scratch包当前不存在，不提供假链接。

## D09 下一步

拆S01串行步骤身份RPC、S02真实响应提取及逐步执行、S03公开整链/事务/失败/耗尽验收，每切片增量测试并保存摘要，完成多切片再回归。

已有PostgresLeaseStore.stage_serial_step_identity/recheck_staged_serial_step（leases/postgres.py约875–1010）在同项目/租约锁下从固定场景重算身份，绑定command/node/fence/完整串行digest/step_number/step_digest，精确重试，校验单快照和完整场景审批；测试test_dataset_postgres.py::test_p05_staged_serial_step_identity已在历史通过。RunnerGateway现只有单快照AuthorizeConnection；proto FormalPlan仅单snapshot/origin，没有串行身份传输，不能声称正式串行执行。S01可先添加明确AuthorizeSerialConnection RPC及typed identity，复用已有存储重检，真实mTLS/PG验证同摘要不同位置、节点/command/fence/审批撤销/过期及默认边界；此切片只RPC不声称已整链。完整串行模型和公开任务准入及Runner执行仍要后续实现。旧单快照兼容性必须保留，不通过删除授权门槛使串行“能跑”。合成Bearer绑定仍仅离线，正式鉴权须另建安全运行时语义。

已有serial模型/离线prepare_next_serial_step/prepare_serial_http_request在http_spec/scenarios.py及固定version store，支持extract/variables/query/body绑定、断言及stop_transaction；响应仅内存repr隐藏，须真实运行时接入。详细既有规格docs/specs/b03-serial-http-scenario-draft/spec.md。

测试注意：真实fixture deployment需PTS_TEST_POSTGRES_DSN；等待注册先查SQL runner_registrations，不可用要求已注册的reconcile_runner轮询。fixture随机application_name并等自己的会话drain再DROP避免handler尾部与DDL死锁。make TESTS参数不安全嵌套-k引号，复杂选择器直接uv run pytest。格式/ruff先过再测试，修失败只跑受影响选择器。

最新：D08已保存并同步main32754b40967338c76681b93558d4abbda27a73a9。证据包/workspace/PTS-D08-evidence.zip，sha256 221d10e120b7fa3aba560310dfd57a4249f2a446aa1bc9c598544f37e57d396b，42文件30.8MB，zip逐文件读回复核。Cloud CI ClickHouse ingest已success；Foundation Linux Python/engine已success、PG在跑、Mac排队，未全绿。当前分支delivery/d09-serial，S01代码/生成绑定/Go及PG测试已实现，未提交；先完成23个RPC增量例/描述符/构建及保存，再S02。报告docs/poc/D09-serial-validation.md。RPC只重检不触发执行，默认节点空；不计完整D09。

S01完成：24个PG/mTLS/config新增例均有通过结果（2+21，增强peer与首个成功后撤权另2含1重跑）；Go8含子例，旧Secret/身份2例通过。原18消息/3枚举/6RPC定义一致只新增2消息1RPC，Ruff155/build/diff过。即将保存delivery/d09-serial，actualHEAD优先；main仍32754b4。下一切片S02需要有界实际响应到断言/提取/变量作用域接入：现有scenarios.prepare_next_serial_step是离线prefix纯函数，可复用解析但必须新加总响应/逐响应/变量预算，拒绝synthetic_bearer；响应只内存，不入metadata/log。步骤RPC当前只对原单快照命令上可信固定位置重检；完整串行计划命令/逐步暂存与事务执行仍需S03设计，不能通过任意改绑原immutable identity绕过。

S02a最新：serial_runtime.py有界事务状态/私有JSON行进程实现，原scenarios.py只抽共用serial_response_variables、离线prepare新增可选SecretResolver（默认旧行为）。26新用例有通过结果（首23过1测试fixture摘要失败，规范化fixture后1过，再2新过）；旧离线SQLite/PG相关34过16.77s。Ruff157/build/diff过，wheel已重装.local/d08-wheel。尚未提交；下步先保存S02a交付分支，再S02b Go桥接真实响应，勿重跑未受影响旧例。main仍32754b4；D08 Foundation Linux PG/Python/engine全部success，Mac两个queued，ClickHouse success。S01已远端ca5099c65fcedd0a8bcee6b177ff13a3dd76ef14，本地delivery/d09-serial clean至该头后开始S02a。S02a不得称为完整D09。

S02b完成待保存：runner/serial_runtime.go私有session在原deadline启动固定Python -I，通过有界scanner/帧准备下一步，核对完整摘要/序号，复用PreparedPlanRow/TargetClient，真实响应限1MiB+1，交Python断言/提取，只有数字样本返回。错误固定无URL/正文，失败/取消回收，旧step对象不重发；未接正式CLI。新Go race13含子例均有通过（11+3含1父组重复），旧TargetClient/Observe/Secret16通过，vet/3二进制构建过。日志.local/delivery/d09-s02b。初轮fixture用了公开草稿不支持超时字段，已遵守base_url/headers规则，超时测试只缩短测试transport期限；失败日志保留。S02a已提交1618f2ae13a9f9df37a68d9bad44463804b7f584；S02b保存后接S03。

S03建议继续拆：a完整SerialDatasetExecutionPlan/固定scenario选择器及私有全计划摘要绑定，b真实PG预留/进度/幂等步完成，c命令cap6/逐步RPC与正式worker，d事务指标/公开结果，e独立进程E2E/恢复。新计划完整摘要应覆盖dataset+固定snapshot，不能仅场景摘要；现有S02a SerialTransaction只hash完整场景，需从已校验全计划构造并重算整份计划digest，不接收任意hash覆盖。Go newSerialSession读取snapshot.payload.steps；全计划输入需改为snapshot字段下读取（旧纯snapshot测试核心可保留但生产只用全计划）。新plan建议kind:'serial'，旧strict单快照不会误接受；先合同/校验后PG与RPC。不改绑原serial_step_identities不可变记录。新全计划需独立进度（command,row_index,current_step,revision）及幂等receipt，授权必须等当前精确位置，不能仅证明属于快照。失败默认stop_transaction应终止该行剩余步并继续下一行；结果保留FAIL，缺停流或指标仍INCONCLUSIVE。重启不能重复当前不确定发流的步骤。单机可做，暂不加用户目标。

S03a完成待保存：leases/plan.py新SerialScenarioVersion、SerialDatasetExecutionSelection/Plan/Admission。新完整plan.kind=serial，hash覆盖dataset+fixedsnapshot；同项目且unique，旧single模型拒绝新kind。SerialTransaction.from_plan重验全文并从全文算SHA，私有CLI按kind分派；Go bridge嵌套snapshot.payload.steps。13新Py有通过（12初过1漏CLI分派失败，补分派并增强reusable负例后2通过）；Go原snapshot+新full-plan3含子例通过2.42s，旧NativePlan29通过0.73s；Ruff158/build/diff过。日志.local/delivery/d09-s03a，wheel已重装.local/d08-wheel。S02b已保存c46946f2c32b8d67559bb313934ccd509a3bbd2d。

重要CI更新：D08 main32754b4 Foundation最终failure但全部Linux作业success；两个Mac作业cancelled且零步骤，注释“The job was not acquired by Runner of type hosted even after multiple attempts”及macOS arm64容量不足。已只rerun_failed_workflow_run_jobs一次（run51333240018），没有改OS或降低检查；尚需查询重试结果。ClickHouse success。注释/状态.local/delivery/d08-e2e/mac-ci-*.json，D08旧zip不包含后续CI文件（原包SHA仍有效）。

S03b具体下一步：单独SerialDatasetExecutionAdmissionRequest只允许固定选择器（新公开API之后接，不放宽现有single端点）；reserve_execution_plan在project锁内读取HttpScenarioDraftVersionStore/read_connection同conn并比对snapshot_digest，构造完整SerialPlan/approval，参数metadata用原store读取；新Binding.submission支持Serial。_BOUND_SUBMISSION须能验证新SerialAdmission；_reserve精确重试检查新serial存储plan全文SHA，原原子资源/rows/Outbox复用。先为_pending_commands加serial=False默认过滤plan.kind，任何旧single列表、AuthorizeConnection和Secret路径都看不到新serial；再加显式list_staged_serial_commands用于内部检查，不能直接打开旧Gateway。_stage_formal_command复用完整审批。测试真实PG新计划原子/重试/并发/撤权/存储破坏/回滚、旧投递拒绝，之后S03c进度/RPC/worker/S03d指标等。新plan已入代码但现PG union还不接受，必须先保留默认拒绝再启用新预留。

S03b完成待保存：SerialDatasetExecutionAdmissionRequest只收固定selector，PG reserve_execution_plan在project锁同conn重建场景/快照，SerialExecutionPlanBinding全文SHA，_BOUND_SUBMISSION支持新类型，精确重试验证存储全文。_pending_commands新增serial=False默认，所有旧列表/旧Authorize/Secret排除新kind；显式list_staged_serial_commands只供内部检查，未启动执行。scheduler原dataset预留复用。16新PG例全部通过（2+11+3），旧HTTP任务16+S01正向1+控制流重放1共18过；Ruff159/build/diff过。初2例失败因PG容器/CH进程已消失，恢复自有PG后2例过；旧CHPID29602现不存在，勿误杀。新PG容器pts-d07-postgres ID77b3b7050636...、同loopback55437、标签pts.task=delivery；CH下次需要时正常启动旧官方binary/config并更新services.json，先检查锁不要删锁。当前磁盘约465MiB。日志.local/delivery/d09-s03b，报告D09-serial-validation.md。S03a已保存baf4c9e9f2db19061276993c36418b421347d253，S03b本轮待保存，main仍32754b4。

S03c下一设计：新增0017 PG serial_command_progress(command_id PK/current_row/current_step/revision/complete/failed_transactions)与serial_step_receipts(command,row,step PK，原revision/成功bool/结果progress)；仅串行_stage_formal_command同事务创建初始progress(start_row,1,0)。新授权必须锁project→lease→command→progress、复核完整plan/原actor/当前approval/有效租约+精确row/step/revision/SHA，不是只证明步骤属于snapshot。步成功advance一步，末步advance行；失败stop_transaction跳到下一行，failed_transactions+1；耗尽行后complete。ConfirmSerialStep精确重试读receipt返回原progress，不重复推进，变换success/revision冲突拒绝。过期/停流不推进，历史迟到ACK可保守拒绝但不能假PASS。原serial_step_identities不可变/旧RPC保持。

后续RPC：SerialStepIdentity可增加optional row_index和revision（保留原3字段），新fullserial授权必须两者present；旧S01无此字段走原旧单快照身份。ConfirmSerialStep新RPC。新cap6和SerialFormalPlan独立RunnerCommand字段，默认旧节点仍不投递。新fullserial_secret需step身份（当前ResolveSecret RPC只支持single）；Provider可抽取共用授权resolver并新增bind_serial以完整plan批准且只允许当前step refs。别为方便用仅场景SHA，必须全文planSHA。

后续Worker：S02私有桥接已真实测试，但尚未置于Supervisor和命令。每行新SerialTransaction，dataset ref/read_policy需在readonly数据DSN验证。每目标连接走精确进度RPC+原origin/IP/port；每完成步骤幂等Confirm后才准备下步。单fence持久claim阻止重启重发未知步骤，不能从不确定进度盲目重跑。事务/步指标只数字，按PG receipts与真实CH completeness判结果；FAIL保留、缺停流/指标INCONCLUSIVE。最后再公开API/全进程E2E。新public单任务当前仍422，勿提前放开。
