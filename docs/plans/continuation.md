# 压缩接续摘要

## 用户目标与执行约定

持续自主完成交付滚动计划，不停在“可以继续”；每轮开始前先保存精简接续记录，再执行任务；结束记录结果后直接下一轮。每任务仅增量测试，多任务后扩大相关消费方，避免反复全量。用户只有一台云机，同机能做则做，指定硬件/独立主机/集群不足记SKIPPED_ENV，不计通过。只对本任务自建回环Mock发流。原Mac dev bundle评审与main同步早已在9dd5dd5完成，当前为后续产品交付。用户已授权修复并同步chkch/PTS main，无需重复确认。不创建子代理。工具没有主动对话压缩接口，本文件用于持久接续，不虚称已调用系统压缩。

## 当前状态 / Git

25包滚动计划见delivery-readiness.md。D01/02/03/05/06/07/08完成；D07本地Bearer模式，D08有限发布HTTP单任务，不是完整产品。D04部分失败（1k明文三次过，1kTLS CONNECT_RATE失败，5k首过/重复失败，1k100msg/s过），不升10k，不做100k/24h/Mac M4认证。D09进行中，D10–24未实现，D25待环境。

main=32754b40967338c76681b93558d4abbda27a73a9（完整D08）。当前delivery/d09-serial，已远端保存S01 ca5099c、S02a 1618f2a、S02b c46946f、S03a baf4c9e、S03b 0b3163ba5790247888677c3af29371f735936d38。后续切片见下文，actual HEAD优先，不要把半成品D09同步main。完整D09后一次快进main，减少重复全套CI。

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

## 已保存 S03c/d 与参数绑定

S03c 629dbd0：0017进度/回执迁移，分配事务位置row_index（非随机物理索引）+step+revision精确身份、单连接permit、幂等完成；True须permit，False可首发前失败，失败转下事务；complete不等于停流/PASS。重建<=20*100历史验证损坏，锁project→lease→command→progress，期限/权限审批重检。profile20事务/100步/256KiB全文。新30PG+旧30消费方过。
S03d c65cfb4：SerialStepIdentity新增optional row_index/revision，新ConfirmSerialStep必须显式succeeded（包括false），旧无位置走原身份不降级。Go5秒新客户端校验基本推进，22新PG/mTLS、强化16负向、Go9新/10旧过。原19消息/3枚举/7方法定义不变，Identity保留原3字段；加2消息1RPC。
参数 a2f8690：data_variables参数名→ASCII列名，txn/data不重，query/body覆盖并集，空映射排除保历史SHA；PG固定schema校验列。Runtime.from_plan私有单行只保留必需标量，缺失/null/容器/非有限/64KiB预算首步前拒绝，txn+data合计64KiB、结束清空。初始{plan,data}帧2MiB但全文仍256KiB，原形状兼容。原始帧/响应/准备输出及时释放。24新unit+3PG、Go新增行值和旧3父子、扩大73旧Python过。

## 最新已完成切片

Bearer已保存e15262b：runtime_bearer_parameter仅声明txn/data，RFC token string<=8192，临时Authorization不进query/body，拒绝synthetic/config.auth/signer/静态Authorization冲突。PG credential列string，23新unit/3PG/Go实际请求、56旧消费者过。日志.local/delivery/d09-bearer；wheel含此改动。

Secret批处理24498b9已保存：Provider.bind仍callable，新增resolve_many一次当前成员/全文审批/受保护文件读取，非空<=64无重复、同项目且固定refs子集。缺任意值整体拒绝，不缓存权限/值。bind_serial以完整SerialDatasetExecutionPlan审批且只当前step refs，严格int/bounded序号。旧Gateway RPC改一次批处理。17新unit过0.81s，18旧PG/mTLS过15.60s；Ruff168/build/format/diff过。日志.local/delivery/d09-secret-batch。下一项proto/Gateway/Go步级RPC+16KiB元数据预算；不要重复已过范围。

## 下一任务及D09缺口

1. 步级Secret：批处理/bind_serial已完成。Gateway ResolveRuntimeSecretsRequest加optional step，fullserial须精确位置/revision，通过recheck_serial_execution_step只读重检（不领permit）。新路径同时需runtime_secret_nodes/serial_step_nodes；旧路径默认隔离serial。16KiB请求预算加入step元数据重算，64refs/128headers/8192值保持。测当前/错误位置/错步refs/撤权/原路径，批次只读一次。
2. 新SerialFormalPlan/RunnerCommand字段和cap6，旧节点不投递；本机Python能力检查后新CLI optin。Supervisor持久fence claim，硬TTL/未知流量不恢复重发。
3. 正式worker读取readonlyPG固定dataset/ref/read_policy的分配行段→每行新私有事务，不将rows当重复次数；row_index=start+ordinal，随机源物理索引另验。Secret先只读重检；每真实dial在origin/IP/port校验后单次permit；样本+断言后幂等Confirm ACK才下一步，不确定ACK仅重试相同回执或终止，绝不重发HTTP。失败转下一行，撤权终止。
4. 指标只数值，不留data/txn/body/headers。v2 spool/CH复用，结果联合PG完成/可信stop/CH完整性；已知失败FAIL，缺stop/metrics INCONCLUSIVE。不同kind同run_id在project锁下拒绝以免共享停止作用域。
5. 公开serial API、真实独立进程E2E/离线补传/批次回归/证据包；完成D09一次同步main、观察CI，然后D10继续。现在未接正式Worker或公开整链，不能称完整D09完成。

## 环境 / 运行命令

/workspace/PTS，uv locked/.venv，Go必须/workspace/scratch/go-sdk/go/bin/go(1.27.5已核官方SHA)；/usr/bin/go是游戏。统一在repo根写文件，Go用go -C runner，避免双runner/路径错误。proto工具.local/proto-tools pinned Go1.36.10/grpc1.6.0，Python grpc_tools1.86/protoc35.1。隔离安装.local/d08-wheel可复用但S03c新wheel尚未重装（当前dist已含0017），后续需要时uv pip --no-deps --reinstall。Go测试PTS_TEST_RECEIPT_PYTHON指定安装解释器。

自有PG17.12容器pts-d07-postgres，ID77b3b7050636...，label pts.task=delivery，docker --host=unix:///var/run/docker.sock，DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test。旧PG容器/CH进程曾在额度中断后消失，已恢复PG并验证pg_isready；CH旧PID29602已不存在，勿误杀重用PID。CH官方25.8.1.5101 binary /workspace/scratch/clickhouse/clickhouse，config /workspace/scratch/clickhouse/runtime/config.xml，HTTP18123/TCP19000，DSN http://pts:pts_test@127.0.0.1:18123/default，下次需要时恢复并更新服务记录，先验证锁/进程，不删data/status锁。原镜像vfs解包无空间，勿再拉/勿全局Docker prune。磁盘约470MiB，2CPU/8GiB。完成全部任务后只清本任务容器/进程，不提前停仍需复用的服务。

日志.local/delivery/d09-s01、s02、s02b、s03a/b/c。旧D06以前scratch包不在本重建目录，不给假链接。Go/CH下载包SHA核验信息保留scratch/verification.json。测试DNS127.0.0.1.nip.io只回环，实际CLI用固定127.0.0.1端点；Go单元用内部lookup钩子，不改宿主DNS/hosts。

测试注意：fixture随机application_name，等自有会话drain再DROP避免handler尾部DDL死锁；初次等注册查SQL，不能用要求已注册的reconcile_runner。缺真实PG在fixture中skip。Ruff format先、check过再pytest；失败只复测影响选择器。make TESTS嵌套-k引号不安全，复杂选择直接uv run pytest。没有新证据/改动不重复全量/密度/长稳/浏览器。授权内测试仅自建回环，不向真实用户目标压测。


## 本轮起始检查点：Secret RPC 收尾

云工作区已恢复；HEAD24498b9，步级Secret RPC未提交。新用例通过记录：2预算unit、25 PG（授权/预算2与负向23）、Go新RPC除边界夹具误差外通过，修正该夹具后单例通过。相关Python103过3.42s，描述符21原消息/3枚举/8方法不变，仅请求追加step5，Ruff170与构建通过。下一步只跑共享消费方PG/Go并保存本切片，不重跑已过新用例。恢复自有PG后继续；CH不需要。

Secret RPC收尾已验证：新PG25有通过记录、预算unit2、相关Python103/PG34均过，Go旧共享RPC与实际桥接3子例race过，vet/build过。协议仅请求追加step5，21其他消息/3枚举/8方法不变。新PG文件已加入CI一次。下一轮先保存起始检查点，再实现cap6/独立SerialFormalPlan投递；未接worker前不开放CLI能力，不同步半成品main。新PG容器IDd5256429f49c，自有label/端口同前。

## 新轮起始：串行命令投递
Secret RPC已保存67d6ac4；本轮只增加cap6、独立SerialFormalPlan及受门控Gateway投递和PG当前审批重检。Go现有客户端明确拒绝新串行字段，不声明cap6；worker后续实现。先测试新门控/撤权/格式，旧发布消费方只在共享选择器变化后抽测。

串行命令切片验证完成：cap6/独立SerialFormalPlan(field6)/PG重检投递；含Secret额外门控，plain无Secret可投。旧Runner不声明cap6且拒绝新/混合字段。新PG17模式有通过记录（14+修正配置3），旧发布共存1过；Go2子例race过，proto22旧消息/8方法保留，vet/build/Ruff/打包过。夹具错误日志保留，不计失败作通过。下一轮固定run_id跨kind约束，再正式Worker/持久claim。

## 新轮起始：run_id类型隔离
命令门控已保存f47b089，未开放Go cap6。下一项在项目与run锁内禁止同一run_id跨serial/其他kind创建不同shard/attempt，保留原精确重试校验；旧历史保留约束，不让共享stop作用域串扰。只测新增双向/并发/历史及原重试消费者。

run类型隔离完成：_reserve统一先项目锁，在run锁后针对新key查询全部历史serial布尔kind冲突，RESERVATION_CONFLICT；保留原精确重试错误语义。12新PG有通过记录（8+修正历史夹具4），5旧并发/重放/损坏消费方过。下一项正式worker前的只读PG行段桥接：完整plan+dataset/policy/分配区间一致性，物理随机索引与事务row_index=start+ordinal分离，必需列和行值有界、无值持久化。
