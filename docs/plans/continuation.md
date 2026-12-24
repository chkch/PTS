# 精简接续记录

## 授权与执行约定

用户要求自主循环完成25包交付计划，每轮开始前保存精简接续记录再执行；轮内按需增量测试，多切片后扩大相关消费方，避免重复全量。没有主动系统上下文压缩API，不虚称已调用；本文件承接状态。原Mac dev bundle评审/同步main已于9dd5dd5完成。允许修复并同步chkch/PTS main，不需重复批准；D09完整验收后一次同步main，不把半成品并入。禁止子代理（当前开发指令）。只有一台云机，同机可做则做，独立主机/Mac/集群缺环境记未验收，不计PASS。仅向自建回环Mock发流。

## 项目与Git

/workspace/PTS；main=32754b40967338c76681b93558d4abbda27a73a9(D08)。当前delivery/d09-serial，最新已同步4b4a0a430592cffa4e4b8a096c94878d672161b2(独立worker)。serial_input Python/Go桥接已保存be8af79；git实际状态优先。报告docs/poc/D09-serial-validation.md；总计划docs/plans/delivery-readiness.md。D01/02/03/05/06/07/08完成，D04部分失败，D09进行中，D10–24未交付，D25缺环境。不称完整产品交付。

CLI push曾403，使用GitHub连接器create_tree→create_commit→update_ref expected_sha/force:false。stage后git diff --cached --name-only -z按UTF8生成tree_elements，base HEAD^{tree}；远端tree必须==git write-tree。大JSON存.local/delivery/<slice>/publish.json；functions.exec内部Promise.allSettled(exec_command)分9000字符读json.dumps片段，max_output_tokens16000，取output以双引号开头一行JSON.parse后拼接。JS length对emoji与Python不同，用Array.from(s).length对Pythonlen。连接器成功再fetch，git diff --cached --exit-code origin/branch，reset --soft。未创建PR，无附件。不要强推main或覆盖未知上游。

## 既有交付证据 / 边界

D04：1k明文三次过；1kTLS CONNECT_RATE失败；5k首过/复测失败；1k100msg/s过；停止升10k，未做100k/24h/MacM4或独立主机认证。
D08：有限固定发布HTTP <=20行、真实Runner+Supervisor/数值spool/mTLS补传/PG停流+CH完整性结果。独立API/CLI/Mock多进程正常及离线恢复各1例通过；Runner参数SELECT角色拒绝控制表，不持有控制DSN/Secretfile；重启不重复流量。证据包/workspace/PTS-D08-evidence.zip 30,808,116字节/42文件，SHA256 221d10e120b7fa3aba560310dfd57a4249f2a446aa1bc9c598544f37e57d396b。当前dist/bin已D09，勿当D08固定产物。Foundation51333240018 Linux成功，CH51333240638成功；MacARM64托管容量不足零步骤取消，只重试失败jobs一次仍取消，不再重试/改OS，不计全绿或Mac认证。旧D06之前scratch档案缺失，勿给假链接。

## D09已实现（仍未正式Worker/公开整链）

- S01 ca5099c：旧单快照serial_step_identities不可变，AuthorizeSerialConnection默认serial_step_nodes空且subset发布正式节点；5s Go客户端。
- 私有SerialTransaction与Python JSON行进程：真实响应断言/提取、每次一个待响应步骤，结束/失败/close清变量，不存响应前缀。正文单1MiB/总4MiB，变量64KiB，快照/准备请求256KiB，初始帧2MiB。Go私有session沿deadline/reap，复用PreparedPlanRow/TargetClient，只返回httpSample数值，拒绝重放。尚非正式执行。
- SerialDatasetExecutionPlan(kind=serial)覆盖固定场景+dataset/ref/policy全文SHA，unique；旧模型/默认命令读取隔离serial。PG项目锁下重建固定版本、审批、原子资源/行段/计划/Outbox。
- 0017进度/回执：row_index=分配start+事务ordinal（非随机物理行号）+step+revision；原子单次permit；成功须permit、false可首发前失败；Confirm幂等，同identity/outcome可重试，冲突拒绝。成功进下一步，末步/失败进下一行，complete不是Stopped/PASS。项目→租约→command→progress锁，3sSQL/锁超时，最多20事务/100步/256KiB全文，重建有界历史验证损坏。proto位置optional presence必需，显式false必需，Go基本进度校验。
- 参数data_variables声明ASCII列、txn/data不重名，query/body绑定覆盖并集；PG固定schema列验证，runtime私有单行标量/非空/64KiB，字面值不递归模板。runtime_bearer_parameter来自声明txn/data，RFC token string<=8192，临时Authorization，不复制query/body；与静态Authorization/auth/signer/synthetic冲突拒绝。空声明排除保旧SHA。
- Secret批次24498b9：Provider.bind callable兼容；resolve_many一次当前成员/全文审批/受保护文件快照，非空<=64无重复同项目且固定refs，缺值整体拒绝、不缓存。bind_serial只当前steprefs、完整计划审批。Secret RPC67d6ac4：请求追加step5，fullserial精确位置/revision，只读重检不领permit，同时需正式/发布/Secret/serial白名单，旧路径隔离serial；精确ref集合。Go传输前校验16KiB，PG预检加入step元数据最坏预算。新PG25、unit2、相关Py103/PG34与Go桥接/旧RPC过。
- 命令f47b089：cap6+RunnerCommand.serial_plan6+SerialFormalPlan(fullplanJSON/SHA)。Gateway要求dataset/stop/formal/published/serial能力和节点开关；含任何Secret还需Secret能力/白名单，无Secret不需要。PG投递项目/租约锁内重检全文/当前角色审批/期限。ACK仅收命令，不领permit。Go现有客户端不声明cap6且拒绝新/混合字段。新PG17模式有通过记录，旧发布共存1过，Go2子例race过。22旧消息/8方法保留，原枚举值不变。
- run隔离c175ccb：所有reserve先项目锁，run锁后新key禁止serial与非serial/未绑定类型跨shard/attempt混用，保留历史，RESERVATION_CONFLICT不消耗行/资源。原精确重试先验摘要和完整存储。新12PG（8+修正历史夹具4）、旧5消费者过。

## 最新已完成实现 / 当前待保存

be8af79参数输入：serial_input私有CLI核对全文SHA/身份/期限/ref/policy/区间，从真实PG reader投影声明列；row_index=start+ordinal，source_row_index独立随机索引；2MiB框、每行64KiB；Go -I桥接stdout限量超限kill/reap，不传普通日志。16unit/2真实PG隔离安装SELECT角色过，控制表读实际拒绝。当前非法行整体准备失败、无目标流量，逐行无效数据策略仍待完善。
574f395循环：每行fresh SerialSession，每dial origin/IP/port后精确permit，Secret当前步骤只读重检；numeric sample后Confirm精确核对row/step/revision/失败数/complete才下一请求。HTTP/断言失败下一行；控制错/未知ACK终止、不重发。清除私有行缓冲。14真实Go/Python/HTTP子例race过。
bdf853a claim：每fence原子mkdir，身份仅version/command/fence/SHA/key，0600/0700，file→dir→root fsync。已存在/空/损坏/改身份都拒绝，部分失败保留，未知流量不重启。11项含子例race过。
4b4a0a4 worker：lease-supervisor私有serial-worker，claim先行、独立组/硬TTL/lifeline、取消关闭socket，正常EOF等退出证明。初始2MiB/请求128KiB/回复4MiB JSON行，重复/未知字段拒绝；父RPC期限min lease，sample<=2000唯一slot，最后trusted Confirm complete+计数吻合才Completed。只传PTS_RUNNER_DATASET_DSN、剔其他PTS控制配置；普通系统env保留。6真实进程HTTP生命周期、Secret最大转义、父deadline及旧Supervisor消费方过。本组参数读取stub，不称PG整链。

数值指标35e6923已保存：serial_metrics.py+runner/serial_metrics.go，v2 Recorder/Spool，workload=http-serial；失败跳步slot验证，完整须全部事务/summary失败与步骤数吻合，否则incomplete，未sent只dropped。最多2000样本/2MiB/120秒窗口，只数值与固定维度，不持久化plan/data/txn/body/headers/Secret。validated_serial_input无DB绑定函数供读取/指标共用，指标可在发流租约结束后封装。18新Python、旧输入16、真实Go/wheel/SQLite三子例、summary JSON标签后的Worker正向race过；Ruff/vet/build/wheel/diff过。首轮Go指标夹具固定ref错被正确拒绝，修正test、诊断代码已移除，不放宽校验。日志.local/delivery/d09-metrics。

## 下一轮任务

1. 保存指标切片，先更新起始接续记录，再接Runner控制会话+run生命周期。保留旧调用/capabilities，显式内部serial optin追加cap6；复用旧published handler以免新节点被旧任务阻塞。后台reconcile/流断取消须覆盖serial。
2. 重要：claim成功后才注册本地run，未知旧claim不能创造Stopped证据。superviseSerialRows目前内部先claim；接run时可拆superviseClaimedSerialRows私有helper。只有实测Worker退出后才terminal；sealSerialMetrics失败保持结果不完整。全部事务耗尽才设置exhaustion，已知失败事务最终FAIL不等于引擎执行未完成。
3. 结果API联合PG精确回执/完成、可信stop与CH完整数值覆盖；缺项INCONCLUSIVE。serial指标有跳过slot，不能套旧单HTTP每行一请求规则。完善非法参数行失败策略（当前准备整体拒绝）后才声称串行失败策略完整。
4. 能力/版本自检后再开放生产CLI cap6与公开serial API，真实同机独立进程PG/CH正常/离线恢复E2E、相关批次回归、证据包。完整D09后一次同步main观察CI，随后D10–25继续。

## 环境与命令

Cloud7dd6752eb0ec8191a95846c97b917a01，2CPU/8GiB，磁盘约218MiB。uv run --locked/.venv Python3.12.14；Go必须/workspace/scratch/go-sdk/go/bin/go1.27.5（/usr/bin/go是游戏），根目录go -C runner防双runner路径。grpc_tools1.86/protoc35.1，.local/proto-tools Go generators1.36.10/grpc1.6.0。proto命令见既有记录/Makefile。不要反复读全部文档或跑全套测试。

自有PG17.12容器pts-d07-postgres，当前IDd5256429f49c...，label pts.task=delivery，512MiB/1CPU，127.0.0.1:55437。docker --host=unix:///var/run/docker.sock。PTS_TEST_POSTGRES_DSN=postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每测试随机schema/appname、等本fixture会话drain再DROP。额度中断可能丢容器，恢复仅本任务环境。CH现未运行，旧PID29602已消失勿误杀；官方binary /workspace/scratch/clickhouse/clickhouse25.8.1.5101，config /workspace/scratch/clickhouse/runtime/config.xml，HTTP18123/TCP19000，DSN http://pts:pts_test@127.0.0.1:18123/default，需要时检查锁/状态再启动，不删status锁。原DockerCH vfs无空间，勿拉大镜像/全局prune。

隔离wheel .local/d08-wheel/bin/python；uv pip install --python ... --no-deps --reinstall dist/pts_platform-0.1.0-py3-none-any.whl；Go桥接PTS_TEST_RECEIPT_PYTHON，PG CLI测试PTS_TEST_RUNTIME_PYTHON指此路径。外部DNS仅127.0.0.1.nip.io回环，Go单元lookup内部钩子固定127.0.0.1，不改hosts。复杂pytest -k用uv直接，make嵌套引号不稳；先Ruff再测试，失败仅复测受影响选择器；测试文件跨目录也需唯一本名。低影响文档只diff。工作期间每60秒内简短中文更新。

## 本轮起始：控制流路由
35e6923已同步；仅接内部显式serial handler/cap6路由、后台reconcile和断流取消。旧调用能力不变，拒绝混合格式；生产CLI仍关闭，下一项持久claim后run生命周期/指标与结果整链。

控制路由切片验证完成待保存：followCommands内部可选serial handler，原调用cap不变，要求published前置且自动dataset/stop/formal/published/serial，Secret可选；新格式明确dispatch，混合拒绝，后台reconcile/流断取消覆盖serial。新5子例+1配置组mTLS race1.151s、旧默认拒绝2子例1.081s，vet/build/diff过。下一项本地run生命周期，claim成功后才创建run，不能对未知旧claim生成Stopped证据；尚未生产CLI optin。

## 本轮起始：本地运行生命周期
路由455b992已保存。先拆claim与已领取worker启动，claim成功后才注册run，未知旧claim不产生stop证据；接指标后按真实进程退出更新terminal/exhaustion。此次不开放CLI，能力探测/合并published处理器随后独立切片。只测领取冲突/失效控制/完成与失败指标、stop证据。

run生命周期完成待保存：serial_workload.go claim成功后才注册run→superviseClaimedSerialRows→sealSerialMetrics→真实退出后terminal/done；未知claim无本地run/stop证据，丢ACK/取消不耗尽，已知失败行全结束可引擎Completed但不是任务PASS。6新真实Worker/HTTP/SQLite场景race9.477s（参数/控制仍fixture）、旧硬TTL过，vet/build/diff过。下一轮Python+Supervisor profile自检，再组合published/serial会话处理器，仍不直接开放生产CLI。

## 本轮起始：运行协议自检
run生命周期ff31916已保存。增加Python安装包与Supervisor profile token预检，有限输出/期限内完成，无PG/目标访问；匹配才允许下一切片组合会话cap6。生产CLI仍关闭。只测匹配/过旧/异常输出/取消。

配对profile完成待保存：Python serial_input --runtime-profile、Supervisor serial-runtime-profile输出pts-serial-runtime-v1；checkSerialRuntime共享3秒/有限1024stdout/kill-reap/拒绝旧组件或取消，不开PG/claim。Python1过0.37s，Go实际安装wheel+Supervisor5子例race2.923s，Ruff/vet/build/wheel/diff过。下一项私有followSerialPreparedPlans组合旧published处理器与serial run，先profile后cap6，不开放CLI；真实mTLS+独立worker+HTTP+spool+stop组合测试。
