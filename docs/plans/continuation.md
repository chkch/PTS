# 精简接续记录

## 授权与执行约定

用户要求自主循环完成25包交付计划，每轮开始前保存精简接续记录再执行；轮内按需增量测试，多切片后扩大相关消费方，避免重复全量。没有主动系统上下文压缩API，不虚称已调用；本文件承接状态。原Mac dev bundle评审/同步main已于9dd5dd5完成。允许修复并同步chkch/PTS main，不需重复批准；D09完整验收后一次同步main，不把半成品并入。禁止子代理（当前开发指令）。只有一台云机，同机可做则做，独立主机/Mac/集群缺环境记未验收，不计PASS。仅向自建回环Mock发流。

## 项目与Git

/workspace/PTS；main=32754b40967338c76681b93558d4abbda27a73a9(D08)。当前delivery/d09-serial，最新已同步c175ccb58c73e17535f1769122989b587e896b03(run类型隔离)。serial_input Python/Go桥接已保存be8af79；git实际状态优先。报告docs/poc/D09-serial-validation.md；总计划docs/plans/delivery-readiness.md。D01/02/03/05/06/07/08完成，D04部分失败，D09进行中，D10–24未交付，D25缺环境。不称完整产品交付。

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

## 当前切片：参数输入准备（待保存）

apps/platform/src/pts_platform/datasets/serial_input.py：私有CLI，完整plan+command身份/期限/ref/policy/行段一致性；实际reader，仅声明列；每行SerialTransaction预检，所有准备完一次输出{rows}，2MiB输入输出。每行row_index=start+ordinal，source_row_index=实际随机物理索引。当前非法行整体准备失败，无目标流量；逐行失败确认在后续Worker实现。
runner/serial_input.go：PlanPreparer.prepareSerialInput私有-I进程，lease deadline、有限stdout、超限kill/reap、stderr丢弃；验证位置presence/null/范围/物理唯一/顺序/对象/64KiB，String/GoString隐藏值。未接CLI能力或Supervisor。
测试：tests/unit/test_serial_input.py 16过0.87s，最终输出移除重复plan后2消费方过0.33s；tests/integration/test_serial_input_postgres.py 2过最终4.10s，安装wheel-I仓库外cwd，参数SELECT角色实测拒绝控制表、真实非零2..5顺序/随机值。Go新组race1.306s，新增null零位置1例race1.099s。unit/PG同名曾收集错误，已重命名PG文件，18例统一收集过。Ruff/格式、vet/build、wheel/sdist/diff过。日志.local/delivery/d09-serial-input。CI追加PG一次。当前安装.local/d08-wheel已含新helper。

## 下一轮任务

1. 保存当前切片后，先存起始检查点，再实现有限串行执行循环：真实prepared rows→每行新SerialSession，按步骤精确row/revision；Secret只读重检后，每真实dial在origin/IP/port检查后单次Authorize permit。样本/断言完成后Confirm ACK才下一步。不确定ACK仅重试相同回执或终止，绝不重发HTTP。失败abort本行/下一行；撤权/未知控制状态终止。已有Confirm客户端只验基本形状，循环须对照已知步骤数/end/失败计数验精确推进。
2. 正式Supervisor独立worker、持久fence/command claim（未知流量不可恢复重发）、硬TTL和流断取消。Runner不持控制DSN/Secret文件。能力/版本检查后再开CLI cap6。
3. 只数值指标，禁止持久化data/txn/body/headers/Secret。v2 spool/CH复用；结果联合PG回执完成、可信stop、完整指标；已知失败FAIL，缺stop/metrics INCONCLUSIVE。PGcomplete不自动Stopped/PASS。
4. 公开serial API/同机独立进程正常与离线恢复E2E/相关批次回归/证据包，完成D09后一次同步main观察CI，然后D10起继续25包路线。

## 环境与命令

Cloud7dd6752eb0ec8191a95846c97b917a01，2CPU/8GiB，磁盘约450MiB。uv run --locked/.venv Python3.12.14；Go必须/workspace/scratch/go-sdk/go/bin/go1.27.5（/usr/bin/go是游戏），根目录go -C runner防双runner路径。grpc_tools1.86/protoc35.1，.local/proto-tools Go generators1.36.10/grpc1.6.0。proto命令见既有记录/Makefile。不要反复读全部文档或跑全套测试。

自有PG17.12容器pts-d07-postgres，当前IDd5256429f49c...，label pts.task=delivery，512MiB/1CPU，127.0.0.1:55437。docker --host=unix:///var/run/docker.sock。PTS_TEST_POSTGRES_DSN=postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每测试随机schema/appname、等本fixture会话drain再DROP。额度中断可能丢容器，恢复仅本任务环境。CH现未运行，旧PID29602已消失勿误杀；官方binary /workspace/scratch/clickhouse/clickhouse25.8.1.5101，config /workspace/scratch/clickhouse/runtime/config.xml，HTTP18123/TCP19000，DSN http://pts:pts_test@127.0.0.1:18123/default，需要时检查锁/状态再启动，不删status锁。原DockerCH vfs无空间，勿拉大镜像/全局prune。

隔离wheel .local/d08-wheel/bin/python；uv pip install --python ... --no-deps --reinstall dist/pts_platform-0.1.0-py3-none-any.whl；Go桥接PTS_TEST_RECEIPT_PYTHON，PG CLI测试PTS_TEST_RUNTIME_PYTHON指此路径。外部DNS仅127.0.0.1.nip.io回环，Go单元lookup内部钩子固定127.0.0.1，不改hosts。复杂pytest -k用uv直接，make嵌套引号不稳；先Ruff再测试，失败仅复测受影响选择器；测试文件跨目录也需唯一本名。低影响文档只diff。工作期间每60秒内简短中文更新。

## 新轮起始：有限执行循环
准备切片be8af79已同步。只做私有循环：每行fresh Session、当前row/revision+step许可/Secret、真实HTTP数值样本、Confirm精确ACK后推进。控制错误/未知ACK终止，不重发；已知步骤失败进入下一行。尚不开放cap6或接Supervisor。增量只测正常/行失败/错ACK/丢ACK/撤权等核心及真实Python/HTTP。

有限循环已验证待保存：runner/serial_execute.go私有executeSerialRows+hooks，仅接受已准备行；每行freshSession、精确身份、每dial许可、Secret重检，sample后Confirm精确推进再下步；控制错/未知ACK终止，普通HTTP/断言失败下一行。行缓冲区完成清除。14新真实HTTP/隔离Python子例race过（正常1+负向10+Secret/Bearer3），旧Secret/data2过，vet/build/diff过。下一轮独立serial-worker/IPC/Supervisor及持久claim，CLI暂不声明cap6。指标slot=(事务ordinal*步骤数)+step-1，失败有空slot，后续新指标封装不能套旧max20单HTTP覆盖规则。

## 新轮起始：持久执行领取
有限循环已保存574f395。下一项仅实现本地每fence一次claim，先持久化不含运行时值的身份后才允许未来Worker发流；并发/重启/空或损坏目录均不重复领取，不重放未知HTTP。CLI cap6仍不开放。

持久claim完成待保存：runner/serial_claim.go每fence原子mkdir，元数据仅版本/command/fence/SHA/key，0600/0700，文件→目录→根fsync；已存在/空/损坏/改身份均ErrConflict，部分失败不删除。新3组11项含子例race过1.023s，vet/build/diff过。下一轮独立serial-worker与有界IPC、Supervisor硬TTL/断流取消，再接run生命周期/CLI optin。

## 新轮起始：独立serial-worker
claim已保存bdf853a。新增独立worker/有界JSON行IPC，父进程代理精确许可/Secret/Confirm及数值样本；Supervisor沿原硬TTL/父lifeline机制停止进程组。先私有接入，不开cap6/公开API。单机增量测试正常/撤权/丢ACK/取消/TTL；旧formal消费方抽测。

独立worker完成待保存：runner/serial_worker.go+cmd/lease-supervisor私有serial-worker模式；claim先行，Supervisor硬TTL/lifeline/组清理，控制取消关闭socket，正常EOF等待退出证据。有界JSON行初始2MiB/request128KiB/reply4MiB，重复/未知字段拒绝，父RPC deadline独立min lease；sample<=2000唯一slot，final需trusted Confirm complete+数量相符。PTS_*仅保留PTS_RUNNER_DATASET_DSN，普通系统env保留。6生命周期真实进程HTTP场景race过（本组参数读取stub，不能称PG整链），最坏Secret帧/非法IPC、父deadline、旧Supervisor消费方过，vet/build/diff过。日志.local/delivery/d09-worker。下一轮接Runner控制会话与run生命周期（复用旧published handler，旧cap不变；新cap6仅显式内部optin）、串行指标/结果后才开生产CLI/公开API。环境磁盘约218MiB，避免无效重编/大镜像。
