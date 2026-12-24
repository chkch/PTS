# 压缩接续摘要

## 用户目标与执行约定

持续自主完成交付滚动计划，不停在“可以继续”；任务结束保存压缩摘要后直接下一任务。每任务仅增量测试，多任务后扩大相关消费方，避免反复全量。用户只有一台云机，同机能做则做，指定硬件/独立主机/集群不足记SKIPPED_ENV，不计通过。只对本任务自建回环Mock发流。原Mac dev bundle评审与main同步早已在9dd5dd5完成，当前为后续产品交付。用户已授权修复并同步chkch/PTS main，无需重复确认。不创建子代理。工具没有主动对话压缩接口，本文件用于持久接续，不虚称已调用系统压缩。

## 当前状态 / Git

25包滚动计划见delivery-readiness.md。D01/02/03/05/06/07/08完成；D07本地Bearer模式，D08有限发布HTTP单任务，不是完整产品。D04部分失败（1k明文三次过，1kTLS CONNECT_RATE失败，5k首过/重复失败，1k100msg/s过），不升10k，不做100k/24h/Mac M4认证。D09进行中，D10–24未实现，D25待环境。

main=32754b40967338c76681b93558d4abbda27a73a9（完整D08）。当前delivery/d09-serial，已远端保存S01 ca5099c、S02a 1618f2a、S02b c46946f、S03a baf4c9e、S03b 0b3163ba5790247888677c3af29371f735936d38。本轮S03c完成待保存（actual HEAD优先），不要把半成品D09同步main。完整D09后一次快进main，减少重复全套CI。

CLI push历史403。GitHub连接器create_tree/create_commit/update_ref可写：stage验证改动，git diff --cached --no-renames --name-status -z生成tree_elements（删sha:null、其他UTF8content），tree须等git write-tree。大JSON写.local/delivery/<slice>/publish.json，functions.exec内exec_command按9000字符JSON切片Promise.allSettled读回拼接，直接传connector。更新ref expected_sha/force:false，fetch核对index==origin/branch再reset --soft。最终main先fetch排除上游变化，不强推。无PR无需创建附件。

## 已完成实现与证据

D08：公开固定发布/参数预留→生产Go pts-runner+Supervisor→真实数值样本/v2 SQLite密封→mTLS补传/CH→PG正常耗尽停流+CH完整计数联合当前结果。逐请求Secret只经Gateway Broker，绑定node/command/fence/全文SHA/当前身份审批/精确refs，原值不入计划/spool/audit。每值8192字节、64refs/128头，控制帧16KiB；旧默认入口继续拒绝。

D08 J04：真实API/审批CLI/Outbox/Gateway/Telemetry/Runner/官方GoHTTPMock独立进程，隔离安装wheel解释器-I、仓库外cwd；Runner仅SELECT参数表，读租约表实际拒绝，无控制DSN/Secretfile。正常1pass30.45s，遥测离线/同root重启1pass28.80s；两次Mock摘要匹配、离线INCONCLUSIVE、补传后PASS且无重复流量。206 Python相关例有通过（首204过2旧空secret_headers兼容回归，修复后直接消费方29过），Go race72+回执18通过。报告docs/poc/D08-*-validation.md。

D08证据包/workspace/PTS-D08-evidence.zip，30.8MB/42文件，SHA256 221d10e120b7fa3aba560310dfd57a4249f2a446aa1bc9c598544f37e57d396b，zip逐文件读回复核。它固定D08产物，当前dist/bin已随D09更新，勿把当前文件误当D08版本。

D08 CI：ClickHouse success，Foundation全部Linux PG/Python/engine success；两Mac ARM64作业零步骤cancelled，注释托管Runner容量不足。已只调用rerun_failed_workflow_run_jobs一次，重试Mac仍同原因取消，停止重试不改OS。成功Linux时间戳未变为复用结果。不是代码失败，不计全绿/Mac认证。run51333240018，CH51333240638，原/重试注释.local/delivery/d08-e2e/mac-ci-*.json。

D09详见docs/poc/D09-serial-validation.md及b03规格：
- S01添加AuthorizeSerialConnection及SerialStepIdentity（三字段plan SHA/step number/step SHA），默认serial_step_nodes空；须正式启用且subset发布节点。复用旧不可变serial_step_identities重检。24新PG/mTLS/config用例、Go8含子例、旧2消费方过。原18消息/3枚举/6RPC不变，仅加2消息/1RPC。
- S02a serial_runtime.py有界事务状态+私有JSON行进程；每次仅一个待响应步骤，增量断言/提取，不存响应前缀，变量完成/失败/关闭清空。正文单1MiB/总4MiB、变量64KiB、快照/准备请求256KiB、帧2MiB，预检支持设置/选择器，拒绝离线synthetic Bearer；Secret只占位符+refs。26新Py及34旧离线SQLite/PG过。
- S02b runner/serial_runtime.go私有session，原deadline启动python-I，有限scanner帧，校验SHA/步骤序号，复用PreparedPlanRow/TargetClient，读实际正文限1MiB+1后交Python断言，只返回httpSample数值，错误固定、回收子进程，旧step不能重发。13新Go含子例真实HTTP/进程race，16旧核心过，vet/构建过；未挂正式CLI。
- S03a SerialDatasetExecutionPlan(kind=serial)/固定选择器/Admission，全文SHA覆盖dataset/ref/策略+固定场景；同项目unique，旧single模型拒绝新kind。SerialTransaction.from_plan重新验全文再算SHA，不接受任意hash覆盖。Go session支持fullplan.snapshot.payload.steps。13新Py、Go3含子例及旧29过。
- S03b SerialDatasetExecutionAdmissionRequest只收固定scenario selector；PG project锁内同conn重建快照/验摘要，原资源/唯一行段/全文计划/Outbox原子预留，当前身份审批重检，精确重试验存储全文。_pending_commands(serial=False)默认隔离新kind，旧Authorize/Secret/所有列表不见新命令；list_staged_serial_commands仅内部检查。16新PG及18旧消费方过。

## 本轮 S03c（完成待保存）

新增0017_serial_execution_progress：serial_command_progress(command,progressJSON)，serial_step_receipts(command,row,step PK + command/revision唯一，identityJSON、connection_authorized、succeeded nullable、progress nullable)。暂存serial命令和初始progress同事务；旧S03b草稿从未执行，迁移安全补齐初始进度。旧serial_step_identities不变。

新leases/serial_progress.py mixin由PostgresLeaseStore继承。SerialExecutionStep绑定全文SHA/row_index/step number/step SHA/revision，row_index是分配行段内事务位置（从start计），不等于随机读取策略下的源数据物理行号。每连接原子领一次permit，重复拒绝。完成True必须有permit；未发流失败False可直接结束事务。精确重复完成返回原progress，改outcome/revision冲突。成功推进一步，末步或失败推进下一事务，failed_transactions累计；complete不代表停流/任务PASS。

每次按至多20×100条回执重建状态，核对当前progress、所有历史回执/挂起许可，拒绝损坏，不从缺失状态假恢复成功。project→lease→command→progress锁，SQL/锁3s，提交前复核期限；授权写connection audit。全文和步骤SHA每上下文只算一次，避免回执重放反复序列化大计划。profile最多20事务/100步/256KiB全文。runtime.check_postgres新增真实表/字段探测。

30新真实PG例全部通过：1主路径2.30s；21边界/并发/回滚13.99s；迁移/健康/预算/锁5例7.10s；字节预算/初始化回滚2例7.02s；非零起点1例1.74s。相关S03b预留+S01正向+健康30例12.95s通过。Ruff162/format/diff、wheel/sdist过，wheel新核心/迁移/runtime逐字节核验(.local/delivery/d09-s03c/wheel-proof.json)。原样本/Body/Secret没有入PG回执。RPC尚未接这些新方法，D09未完成。下一步保存S03c分支与摘要后直接S03d。

## 下一步 S03d 及剩余缺口

1. 传输：SerialStepIdentity加optional row_index/revision（保留原3字段）；新完整计划必须两者present，旧S01无此字段走旧身份。ConfirmSerialStep RPC带optional succeeded、返回SerialProgress；新SerialFormalPlan(plan SHA/fullplan JSON)和RunnerCommand独立字段，cap6默认不宣告。旧节点仍不投递。新AuthorizeSerial走authorize_serial_execution_step（单permit），Secret先用recheck_serial_execution_step（不领permit）。RPC保留固定错误/5s客户端期限/当前node whitelist。
2. Secret：ResolveRuntimeSecrets加optional step identity，新fullplan必须当前精确位置/refs；Provider抽共用授权函数再bind_serial，以全文plan授权但仅允许当前step refs。旧single路径和默认拒绝保留。新step元数据占字节后重算16KiB SecretRequest preflight，勿沿用旧边界误超帧。
3. 正式worker/参数：S02桥接还未置Supervisor/命令。每事务新状态，readonly PG验证固定数据/ref/read_policy，实际数据按策略读；还缺真实`${data.*}`或等价固定列绑定（现B03只txn前序变量），需要固定声明/列校验/逐行私有值，不可只把rows当重复次数就宣称参数交付。参数值不入命令/日志。row_index是事务位置，源reader随机物理index另验。
4. 执行：每目标连接领精确permit后保留origin/IP/port校验，样本后幂等Confirm ACK才准备下一步。失败终止本事务转下一行；ACK不确定则只重试相同回执或终止，不能重发目标。单fence持久claim和Supervisor硬TTL阻止重启未知步骤重复。进度完成仍需可信停流。
5. 指标/结果/公开E2E：仅数值样本，v2 spool/CH复用，按PG回执/真实CH完整性判事务与步。已知失败FAIL，缺停流/指标INCONCLUSIVE。公开HTTP和serial同run_id不能混kind意外共享stop scope，须在PG project锁内约束。最后公开API、真实独立进程E2E/恢复后批次回归/证据包，一次main同步，再D10继续。

## 环境 / 运行命令

/workspace/PTS，uv locked/.venv，Go必须/workspace/scratch/go-sdk/go/bin/go(1.27.5已核官方SHA)；/usr/bin/go是游戏。统一在repo根写文件，Go用go -C runner，避免双runner/路径错误。proto工具.local/proto-tools pinned Go1.36.10/grpc1.6.0，Python grpc_tools1.86/protoc35.1。隔离安装.local/d08-wheel可复用但S03c新wheel尚未重装（当前dist已含0017），后续需要时uv pip --no-deps --reinstall。Go测试PTS_TEST_RECEIPT_PYTHON指定安装解释器。

自有PG17.12容器pts-d07-postgres，ID77b3b7050636...，label pts.task=delivery，docker --host=unix:///var/run/docker.sock，DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test。旧PG容器/CH进程曾在额度中断后消失，已恢复PG并验证pg_isready；CH旧PID29602已不存在，勿误杀重用PID。CH官方25.8.1.5101 binary /workspace/scratch/clickhouse/clickhouse，config /workspace/scratch/clickhouse/runtime/config.xml，HTTP18123/TCP19000，DSN http://pts:pts_test@127.0.0.1:18123/default，下次需要时恢复并更新服务记录，先验证锁/进程，不删data/status锁。原镜像vfs解包无空间，勿再拉/勿全局Docker prune。磁盘约470MiB，2CPU/8GiB。完成全部任务后只清本任务容器/进程，不提前停仍需复用的服务。

日志.local/delivery/d09-s01、s02、s02b、s03a/b/c。旧D06以前scratch包不在本重建目录，不给假链接。Go/CH下载包SHA核验信息保留scratch/verification.json。测试DNS127.0.0.1.nip.io只回环，实际CLI用固定127.0.0.1端点；Go单元用内部lookup钩子，不改宿主DNS/hosts。

测试注意：fixture随机application_name，等自有会话drain再DROP避免handler尾部DDL死锁；初次等注册查SQL，不能用要求已注册的reconcile_runner。缺真实PG在fixture中skip。Ruff format先、check过再pytest；失败只复测影响选择器。make TESTS嵌套-k引号不安全，复杂选择直接uv run pytest。没有新证据/改动不重复全量/密度/长稳/浏览器。授权内测试仅自建回环，不向真实用户目标压测。

最新S03c已保存629dbd0e7f4912b0f4426479f9daa75500392d4f，当前S03d步骤RPC完成待保存。proto.SerialStepIdentity加optional row_index/revision（原3字段不变），新ConfirmSerialStep RPC+SerialProgress/ConfirmRequest2消息，原19消息完整/3枚举/7旧方法不变。Gateway只有HasField双presence时调用新单permit，旧无字段走S01不降级，完成确认必有succeeded（false也显式）。Go新增AuthorizeSerialExecutionStep/ConfirmSerialExecutionStep，5s/bounds/revision与基础推进形状检查，无目标重试。22新PG/mTLS通过（2+20），加强16个Confirm负向再过；旧RPC3、Go新9含子例/旧10含子例过。Ruff163/build/diff过；日志.local/delivery/d09-s03d，compat.json。未加入cap6/SerialFormalPlan/投递/Worker，勿宣称已运行完整任务。保存切片和摘要后继续，不重复已过scope。

后续参数/鉴权必须落地：当前B03变量只txn前序，data文件在计划里但尚未绑定到真正请求。可加固定data_variables{参数名:列名}独立声明（旧variables仍只txn），exclude_if empty保历史摘要，txn/data参数不得重名，query/body绑定覆盖二者；PG用固定dataset metadata验列名，Runtime每事务私有data值、总64KiB、标量/无递归解释，不入命令/日志，关闭清空。真实Bearer链不能删synthetic_bearer门槛，应另建明确runtime_bearer_parameter绑定，值只来自已声明参数，必须string/RFC安全/8192字节、无静态Authorization/auth冲突，在临时Request注入且repr隐藏；原synthetic仍仅离线。完整plan SHA包含新声明，每步相同目标/审批重检。接入前仍不称D09完成。

S03d已保存c65cfb4f00854f53a264a005b17c71982be251ea。当前“固定数据绑定核心”完成待保存：scenarios.StepOptions新增data_variables{参数名:ASCII列名<=128}，exclude_if empty保历史SHA，与txn名不能重，query/body绑定覆盖并集，保存/快照两个include白名单都已补。prepare_next_serial_step可选data_values仅离线映射；Runtime.from_plan(data_values=...)私有单行输入，复制并仅保留所需列，缺失/null/容器/非有限值/超预算首步前拒绝，Data+Txn合计64KiB，完成/失败/close清空。main协议新增{plan:全文计划,data:行值}形状，原全文/旧snapshot形状兼容；原始输入帧、输出request、response/base64帧及时释放。initial wire cap2MiB允许JSON转义，canonical plan256KiB/data64KiB独立检查。Go bridge支持wrapper并保持SHA/steps计数验证。

PG reserve在既有全文/20行/256KiB检查里新增neededCols subset request.dataset.metadata.columns，公开场景声明保存/快照保留，但旧公开/runs仍拒serial。新unit24（19+5）/PG3都过，Go新data真实请求1+原success/fullplan2（含父4项）过；旧Runtime26+plan13+离线34共73过11.78s。Ruff165/build/diff过。日志.local/delivery/d09-data；新测试test_serial_data_variables.py、test_serial_data_columns.py。正式Worker还没有从实际分配行段取数进请求，不称整链。下一项独立runtime_bearer_parameter安全动态鉴权（勿删synthetic门槛），然后步级Secret/cap6/Worker/指标/公开E2E。

环境：.local/d08-wheel已装data改动初版（最新列名语法收紧之后最终wheel未重装；需要时reinstall当前dist）。PG自有容器仍在；CH仍未恢复。main32754b4不变，D09交付分支继续分切片保存，完成D09后一次main同步。勿重跑本轮已过27新Py/73批次，无新增问题只测后续增量。
