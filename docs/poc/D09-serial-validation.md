# D09 串行正式执行验证

## S01 步骤身份 RPC

新增 `AuthorizeSerialConnection` 与 `SerialStepIdentity`，只做当前步骤重检。请求绑定 command/fencing token、完整串行计划摘要、1–100 的确切步骤序号及步骤摘要；节点由 mTLS 证书取得，客户端不能指定身份。Gateway 调用既有 PostgreSQL `recheck_staged_serial_step`，在原项目/租约锁下读取可信暂存身份，从固定场景重新推导，复核单快照和完整串行审批、当前成员及租约有效期。相同快照在两个位置出现时，摘要相同也不允许换序号。

能力默认关闭。`create_server(serial_step_nodes=...)` 与 CLI `--serial-step-nodes` 的节点必须属于 `published_job_nodes` / `--published-http-nodes`，且启用正式计划。不提供节点清单时 RPC 拒绝。Runner 无法通过 RPC 新增或换绑步骤；可信身份仍由服务端内部暂存操作创建。现有单快照协议及执行方式保持原契约。

Go `RunnerGateway.AuthorizeSerialStep` 验证字段并在最多 5 秒内传输确切身份，保留服务器拒绝。它仅返回一次授权检查结果；真正串行执行必须在每次目标连接时重查，并继续固定 origin/IP/端口检查。S02/S03 尚未接入，不能将本切片称为完整串行执行。

增量证据在 `.local/delivery/d09-s01`。协议描述符比较确认原 18 消息、3 枚举、6 RPC 定义完全一致，只增加两消息和一个 RPC。Go race 新增 2 个顶层/6 个子例通过，包含精确线传、服务器第二次撤权拒绝及非法参数在发送前拒绝。真实 PG/mTLS 首组 2 例通过（4.16 秒）；其余 21 例通过（28.13 秒），再加强已注册 peer 节点拒绝及同连接首个授权后撤销审批两例通过（4.08 秒）；合计 24 个新增保留用例有通过结果。旧 Secret 授权与旧 Gateway 身份回归 2 例通过（5.62 秒）。Ruff 155 文件、diff 检查和 wheel/sdist 构建通过。测试不解析或访问业务目标，不写入合成完成或指标。

初次测试收集误用了不存在的模型模块名，已改为 `http_spec.scenarios`，保留原错误日志；仅重试对应选择器。

## 尚待完成

S02 需要实际 Runner 的有界响应提取、事务内变量作用域与逐步执行；S03 需要公开固定串行计划的预留/命令绑定、事务指标、失败策略、参数耗尽及独立进程整链。D09 保持进行中。原离线合成 Bearer 仍不能用于正式执行。

## S02a 有界事务状态与私有进程协议

新增 `serial_runtime.SerialTransaction` 与 `python -I -m pts_platform.serial_runtime`。固定快照复制并重新验摘要，预先拒绝不支持的请求设置、选择器及离线合成 Bearer。按实际响应增量断言/提取，只保留事务变量，不保留响应前缀；一次只允许一个等待响应的步骤，失败/关闭/完成清空变量。不同事务使用独立状态。

单响应 1 MiB、事务累计正文 4 MiB、变量规范 JSON 64 KiB、固定快照和准备请求各 256 KiB，私有输入帧 2 MiB。默认只接受 2xx；声明 expected_status 时按该状态断言。最后一步仍须断言通过。Secret 只输出引用和原占位符，后续沿用 Go 的逐请求解析，Python 不取实际值。旧离线准备复用同一响应断言/提取函数，原入口默认不解析 Secret。

26 个新增用例有通过结果：首轮 23 通过、1 个合成快照测试因空映射规范化而摘要不符，修复测试夹具后该例通过；新增不支持选择器预检和私有进程完整成功协议两例通过。覆盖 false/0/空串、编码、非递归模板文本、未映射字段不传递、状态/正文断言、大小预算、序号约束、跨事务隔离、快照外部修改及错误不回显。34 个旧离线 SQLite/PG 消费方通过（16.77 秒）。Ruff157、格式、diff、wheel/sdist 构建通过。

本切片完成运行时状态与私有管道，没有把它作为公开串行任务交付。S02b 接入 Go 的租约期限内进程和真实请求，S03 仍需完整固定串行计划的控制面命令及事务验收。

## S02b Go 私有桥接与真实请求

`runner/serial_runtime.go` 在原租约 deadline 内启动固定 `python -I` 运行时，通过私有 stdin/stdout 协议准备下一步。Go 核对完整摘要、精确递增序号和步骤摘要格式，沿用有限请求解码、TargetClient 固定数字端点和每连接授权；实际读取最多 1 MiB+1 的响应，交给私有进程断言/提取，只返回数字样本。不会回传服务端正文或网络错误文本。失败/取消后关闭并有界回收子进程，旧步骤对象不可再次发送；暂未挂入正式调度入口。

真实回环 HTTP + 独立已安装 Python 运行时的 Go race 新增 13 项（含子例）均有通过结果。包含成功两步、最终断言失败、非法 JSON、超大正文、次步撤权、正文超时、逐请求 Secret、预期 404、DNS 解析到未授权地址、完整摘要不符、无期限拒绝、取消回收和旧步骤零流量重放拒绝。旧 TargetClient/HTTP 观察/Secret 消费方另外 16 项通过，未重跑已通过的 Python 范围。Go vet 和三个正式二进制构建通过。

首轮夹具将超时字段写入当前只支持 base_url/headers 的草稿 API，未发流即拒绝；已恢复公开草稿规则，超时单例仅在测试传输层缩短期限。原失败日志保留。这里验证私有执行核心，PG/mTLS 授权通道另在 S01 验证；完整公开串行命令、事务指标与端到端仍为 S03 待办，不能宣称 D09 完成。

## S03a 完整计划摘要

新增 `SerialDatasetExecutionPlan(kind=serial)`、固定 `SerialScenarioVersion` 选择器和准入模型。完整审批摘要覆盖 schema、kind、固定场景快照、参数版本/ref/读取策略；所有输入须在同一项目，原单快照模型拒绝该类型。快照只有调用方传入的选择器概念，公开准入和 PG 解析仍待 S03b，不接收客户端任意快照作为公开执行输入。

私有运行时从完整计划重新验证并计算摘要，不接受任意摘要覆盖。Go 桥接读取完整计划内的场景步骤，同时保留原核心测试快照输入；后续正式命令必须提供完整计划。13 个新增 Python 模型/管道用例有通过结果（首轮12过、缺完整计划CLI分派1失败，补齐后该例和增强unique模式例2过）；Go race 完整计划与原纯快照成功消费组3项含子例通过（2.42 秒），旧单快照渲染29例通过（0.73 秒）。Ruff158、格式/diff、wheel/sdist 构建通过。仍未完成公开串行任务。

D08 main 的 Linux PG/Python/引擎及 ClickHouse CI 均成功；两个 macOS ARM64 作业未开始，GitHub 注释为托管 Runner 容量不足。只重试未成功作业一次，不重跑成功作业；后续状态以实际查询为准，不能记全绿。

## S03b PostgreSQL 固定源与原子预留

新增内部固定选择器准入，在原项目事务锁内从 PG 场景版本库重建固定快照并比对场景/快照摘要；参数版本/策略继续进入原资源账本、唯一行段、计划和 Outbox 的同一事务。完整计划审批和原发起者在预留及暂存时重检，精确重试复核存储的全文摘要。没有修改数据库 schema。

所有旧命令读取、单快照连接授权与发布投递默认排除 `kind=serial`。显式内部 `list_staged_serial_commands` 仅供可信控制代码检查固定输入；不会启动执行，也不把新类型交给旧客户端。普通发布任务可以与隐藏的串行命令共存并继续正常投递。旧公开单任务 API 对串行选择器仍返回 422。

16 个新增真实 PG 用例通过（2 例 2.01 秒、11 例 7.95 秒、暂存撤权/损坏 3 例 2.59 秒）。覆盖精确重试、并发唯一 fence、完整源校验、仅场景/单快照审批拒绝、当前角色重检、Outbox 故障全回滚、存储损坏、暂存撤权及旧入口隔离。共享代码调整后扩大至旧 HTTP 任务、步骤 RPC 正向和控制流重放，18 例通过（10.09 秒）。Ruff159、格式/diff、wheel/sdist 构建通过。

初次两例因上轮自有 PG 容器已消失而连接拒绝，没有进入用例；已仅恢复本任务临时 PostgreSQL 并重跑这两例通过。旧 CH 进程也已消失，留待需要真实 CH 时恢复，不复用旧 PID。环境错误日志单独保留，未计通过。

下一阶段为精确行/步骤/revision 的 PG 进度、幂等步骤完成、能力协商和正式 Worker；随后才是事务指标/结果与公开整链。D09 仍未完成。

## S03c 精确进度、单次许可与幂等回执

新增迁移 `0017_serial_execution_progress`，保存每命令的行段内事务位置、步骤和 revision，以及不含运行时值的连接许可/完成回执。串行命令与初始进度在同一 Outbox 暂存事务创建；旧草稿命令始终未投递执行，可安全补齐初始进度。原 `serial_step_identities` 不换绑。

每次新连接原子领取一次当前步骤许可；同一步重复许可被拒绝。完成确认要求原命令/node/fence/完整计划/位置/步骤摘要/revision，成功必须有原许可；未发流的失败可直接结束当前事务。精确重复完成返回原结果，变换 outcome 或 revision 拒绝。成功推进一步，末步或失败推进下一事务；全部行耗尽后只标进度 complete，不能释放租约或声称任务 PASS。每次读取从至多 20×100 个有界回执重建状态，校验存储进度、未完成许可与历史回执，拒绝损坏。

全程沿用项目→租约→命令→进度锁及当前身份/审批，SQL/锁设 3 秒局部超时；连接许可写审计，提交前再次检查租约期限。有限计划最多 20 个事务、100 步、256 KiB 完整计划。健康检查实际探测新表及字段，wheel 包含新迁移/核心文件已逐字节核对。

30 个新增真实 PG 用例通过：主路径1例2.30秒；21个并发/重放/边界/回滚例13.99秒；迁移补齐、健康损坏恢复、行预算、锁超时5例7.10秒；完整计划字节预算与初始化失败回滚2例7.02秒；非零行段起点1例1.74秒。多个切片后扩大到 S03b 预留、S01 RPC 正向和健康消费方30例通过（12.95秒）。Ruff162、格式/diff、wheel/sdist 构建通过。这里只验证 PG 控制核心，无实际目标流量，不等于完整串行执行。

D08 main 的 Mac 容量错误在一次重试后仍未取得托管 Runner、零步骤取消。成功 Linux 作业的开始/完成时间未变化，复用原成功结果；停止继续重试，不改变原 macOS 检查。该环境验证未通过，Linux/ClickHouse 结果保留。

## S03d 完整计划步骤 RPC

`SerialStepIdentity` 只追加 optional row_index/revision，完整命令必须两个字段都显式存在（0 是合法值，不能用 getter 默认值替代 presence）。旧无位置字段仍走 S01 的旧单快照身份，不接受完整串行命令。新完整分支领单次连接许可；`ConfirmSerialStep` 必须显式提交 succeeded，false 也需完整位置及相同权限。返回的进度不代表任务成功。

Go 增加有界 5 秒的新授权/完成客户端，检查位置、显式 false 和回执进度形状/revision；不重试目标流量。22 个新真实 PG/mTLS 用例通过（2例2.91秒，20例17.15秒），加强的16个负向完成确认再次通过（12.91秒），包含节点默认拒绝、缺字段、错误位置/fence、过期、撤权、重复许可/回执及冲突。旧S01和Secret三例通过（5.14秒）。Go新RPC9项含子例、旧身份/私有执行消费方10项通过。

描述符比较确认原19消息完整不变，SerialStepIdentity原3字段不变仅加4/5，原3枚举及7方法定义不变；只新增2消息和1方法。Ruff163/格式/diff、wheel/sdist构建通过。完整命令capability、参数/动态鉴权、Secret步级作用域、正式Worker/指标/公开E2E仍未接入，D09不能记完成。

## 固定参数列声明与私有行值

新增 `data_variables`（步骤参数名→固定列名），与 txn 参数不得重名，固定 query/body 绑定必须覆盖二者。列名沿用参数文件的 ASCII 名称语法，空声明不改变历史摘要；保存/读回/快照完整保留新声明。PG 在预留前按固定参数版本的 schema 校验所有引用列，未知或大小写不匹配均不分配资源。

事务核心接收单行私有值，只保留声明使用的列，作为字面量绑定，不递归解释模板文本；缺失/null/容器/非有限值或超预算在首步前拒绝。数据与 txn 值共享 64 KiB 状态预算，完成/失败/关闭清空。私有初始帧允许最多2MiB JSON编码开销，但规范计划仍256KiB、行值仍64KiB；输入帧/响应正文及准备请求输出后立即释放，不保留额外副本。

24 个新增单元用例通过（19例1.11秒，列语法5例0.39秒）；公开场景保存/快照与实际PG列校验3例通过（3.62秒）；Go独立Python+真实HTTP的新增行值单例及旧纯快照/完整计划两例通过（父组4项2.90秒）。多个切片后扩大到旧事务、全文计划及离线SQLite/PG消费者73例全部通过（11.78秒）。Ruff165、格式/diff、wheel/sdist构建通过。

这证明参数绑定核心和固定声明准入；正式Worker从分配行段读取并传入数据的链路仍待接入。动态Bearer、步级Secret、正式命令/能力、指标与完整E2E均未完成，不把本节当作完整参数任务交付。

## 真实响应 / 参数 Bearer 绑定

新增显式 `runtime_bearer_parameter`，值只能来自已声明 txn/data 参数，以有界 RFC token 校验后注入临时 Authorization，不进入 query/body 绑定。拒绝静态 Authorization、config.auth、签名器或离线 synthetic 混用；原 synthetic 仍仅离线。空选项不改变历史摘要。PG 预留要求用作 Bearer 的数据列类型为 string；事务数据的非法 token 在首步前拒绝，前序响应提取值在准备使用该值的步骤前校验。允许其他显式 Secret 头与动态 Bearer 共存。

23 个新增单元用例有通过结果：首轮21过、1个夹具错误（旧敏感头规则先拒绝字面值）；改为合法 SecretRef 后该选择器2例通过，额外 Secret 共存1例通过。3个新增真实PG/公开保存例有通过结果：首轮2过，1个清理断言误写表名，修正夹具后该例通过。真实Go/Python/HTTP Bearer及原Secret消费方3项含父例通过（2.548秒），56个旧事务/数据/离线鉴权消费者通过（5.73秒）。CI 去重了三个已有PG文件并纳入新声明用例，避免同批重复执行。Ruff167/格式/diff、Go vet、wheel/sdist构建通过。日志 `.local/delivery/d09-bearer`。

这验证运行时参数到请求头的核心链路，正式Worker、步级Secret、capability、指标与公开整链仍待完成，D09保持进行中。

## Secret 批处理与步骤引用作用域核心

`ProjectSecretProvider.bind` 保持逐引用 callable 接口，新增 `resolve_many`：先验证同项目、非空/无重复/最多64条且为固定引用子集；每批一次成员读取、当前全文审批和受保护 Secret 文件快照，缺任意值整体拒绝。每次调用重新读取，不缓存权限/值。新增 `bind_serial` 使用完整串行计划授权，仅绑定给定步骤的固定引用，不把场景摘要或单步骤计划替代全文审批。旧 Gateway Secret RPC 使用一次批处理。

17个新增单元用例通过（0.81秒），覆盖批次一致性、准确全文审批、跨步骤拒绝、严格序号、权限/文件撤销和轮换后立即生效；旧真实PG/mTLS授权与默认拒绝18例通过（15.60秒）。Ruff168/格式/diff和wheel/sdist通过。日志 `.local/delivery/d09-secret-batch`。这只完成Provider核心及旧RPC优化，完整串行命令的步级RPC仍为下一切片。

## 完整串行命令的步级 Secret RPC

ResolveRuntimeSecretsRequest 仅追加 step=5；完整串行命令必须提供当前行、步骤、摘要和 revision，且同时通过正式、发布、Secret、串行节点白名单。只读重检当前进度，不领取连接许可；精确引用集合只含当前步骤，按完整计划审批且每批读取一次 Secret 文件。旧无 step 请求继续隔离串行命令。Go 客户端在传输前验证身份、引用和16KiB请求上限，服务端预留前的预算计入新增身份元数据。

2个新增预算单元用例、25个真实PG/mTLS用例均有通过结果；授权/预算夹具修正后仅重跑失败2例，负向23例21.73秒。Go新增RPC覆盖正确值、非法返回和11种传输前拒绝；边界夹具修正后仅复测该子例通过。多个切片后扩大相关Python103例3.42秒、PG预留与旧Secret34例29.95秒、旧Go Secret/步骤RPC及真实Go/Python/HTTP三种桥接路径均通过race。首次Go桥接选择器未匹配，已纠正并确认实际运行三个子例，未把空测试计入通过。Ruff170、格式/diff、Go vet/build、wheel/sdist通过。协议比较确认21个其他消息、3枚举、8方法不变，原请求字段1–4不变。CI仅追加新的PG用例文件一次。日志.local/delivery/d09-secret-rpc。

正式串行命令投递、能力协商、Worker、指标和公开整链仍待实现，D09保持进行中。

## 串行命令格式与能力门控

追加capability6及RunnerCommand.serial_plan字段6，独立SerialFormalPlan包含完整固定计划JSON和全文SHA；不以单步骤FormalPlan代替。Gateway同时要求dataset/stop/formal/published/serial能力、正式开关和发布/串行节点白名单；含Secret的任意步骤还需Secret能力及白名单，无Secret计划不依赖Secret能力。PG投递在项目/租约锁内重读计划、原发起者当前审批/角色与期限。ACK只标记收到命令，不领取许可、不产生回执。现有Go Runner不声明cap6，并显式拒绝包含新字段的命令，含旧新字段混用也拒绝。

17个新增PG/mTLS模式均有通过记录：首轮夹具错表名导致失败；修正后14过、2因测试配置违反既有开关依赖而失败，调整为合法禁用配置后只重测这2例及新增无Secret例，3过7.76秒。旧发布与串行共存消费方1例通过。Go拒绝新命令及混合命令2子例race通过1.094秒。Ruff/格式、Go vet/build、wheel/sdist与diff通过。描述符移除新增消息/字段/枚举值后逐字节等同旧描述符，22旧消息/8方法保留，原枚举值不变。日志.local/delivery/d09-command。

正式Worker和CLI能力声明尚未实现，本节不代表串行任务已执行。

## 同一 run_id 的执行类型隔离

所有预留先取得项目锁，并在既有run锁下检查同项目/run历史：串行计划与非串行/未绑定计划不能以不同shard或attempt混用。沿用RESERVATION_CONFLICT，不消费参数行、不写新租约/Outbox；原key精确重试仍先验证原摘要及存储全文。过期历史也保留类型约束，同类多分片和不同run继续允许。

12个新增真实PG用例有通过结果：首轮8过，4个历史夹具直接改status违反原DB约束；改为设置过去期限后调用正式reap_expired，仅这4例重测通过3.99秒。覆盖两方向含未绑定参数任务、并发唯一胜出、历史、多分片和独立run。旧租约并发/项目作用域/摘要重放及串行存储损坏5个直接消费方通过3.00秒。Ruff/格式/diff及wheel/sdist通过。日志.local/delivery/d09-run-scope。

## 私有参数行准备与Go有界桥接

新增独立serial_input私有CLI，核对完整串行计划SHA、命令/租约身份、期限、固定dataset/ref/read_policy及最多20行分配区间后，复用真实参数reader，只投影步骤声明列。每行以SerialTransaction校验标量/必需值/64KiB共享状态与动态Bearer，所有准备完成后一次输出至私有管道，输入输出均限2MiB。事务row_index=start+ordinal，source_row_index独立保留实际读取次序；随机顺序复现固定seed。不持久化行值，不写普通日志。当前准备阶段对非法行整体失败且不发流；逐行失败回执属于后续正式Worker工作。

Go新增私有PlanPreparer桥接，-I隔离解释器、租约期限内运行、有限stdout读取，超限主动kill/reap，stderr丢弃；验证连续事务位置/物理索引不重复且在区间内、sequential次序、必需显式位置（null不作0）、对象形状及数据大小，格式化结构隐藏行值。CLI没有正式执行入口，不声明cap6。

16个新增单元用例通过0.87秒，最终输出去除重复plan后重测2个直接消费方0.33秒。2个真实PG/隔离安装wheel CLI用例通过：SELECT参数表角色实测拒绝读控制租约表，仓库外cwd，非零起点2..5，顺序/随机实际值与物理行一致；最终wheel两例再次通过4.10秒。Go新输入/畸形帧/输出超限/进程失败与取消race组通过1.306秒，新增零位置null拒绝单例通过1.099秒。合并收集发现unit/integration文件同名，已重命名PG文件且18例统一收集通过，未把收集错误当测试通过。Ruff/格式、Go vet/build、wheel/sdist、diff通过；CI追加新PG文件一次。日志.local/delivery/d09-serial-input。

这是私有数据准备，不是正式Supervisor/HTTP事务/指标或公开E2E交付。

## 有限行/步骤执行循环

新增私有executeSerialRows：每行启动全新SerialSession，实际请求绑定当前row_index/revision，临时TargetClient复用origin/IP/port校验后才领取单次许可，Secret按当前身份只读解析。只输出数值样本；收到Confirm后逐字段验证预期下一行/步骤/revision/失败事务数/complete，再开始后续请求。断言/请求已知失败结束本行并进入下一行；授权/Secret控制错误、未知ACK、错误进度或样本写入失败立即停止，不把控制撤权记为普通行失败，不重发HTTP。结束清除私有行数据缓冲区。PG完成仍不代表停流/PASS。

14个新增真实Go/隔离Python/HTTP子场景race通过：正常1例2.003秒，步骤失败/丢ACK/5种错误进度/撤权/样本失败10例7.873秒，动态Bearer/逐步Secret/Secret撤权3例3.480秒。Mock计数确认不确定后仅原HTTP一次，无后续或重发；失败行后新行使用独立提取状态。旧Secret与data私有执行两子例扩大回归通过。Go vet/build及diff通过。日志.local/delivery/d09-execute。

此循环的控制回调由测试实现，未接正式独立Supervisor、持久claim、指标落盘或公开API，不能算完整D09验收。

## 每fence一次的持久执行领取

新增私有claimSerialCommand，在启动未来Worker前以原子mkdir领取fence，保存版本/command_id/fence/全文SHA/租约key，文件0600、目录0700，依次同步文件、claim目录和执行根目录。没有运行时值或完整计划。已存在的目录、空记录、损坏文件或同fence变换身份均返回冲突；部分写失败保留标记，未知流量不重新执行。取消/非法命令不会新建有效领取。该能力尚未接正式执行入口。

新增3组共11项含子例race通过1.023秒：8个并发只有一个成功、重开Executor/改身份拒绝、3种不完整标记拒绝、5种取消/非法输入不留文件。Go vet/build及diff通过。日志.local/delivery/d09-claim。未通过故障注入模拟断电，不声称存储硬件级故障认证。

## 独立 serial-worker / 私有IPC / Supervisor

lease-supervisor追加私有serial-worker模式，子进程先准备参数，再运行逐行循环；父进程代理步骤许可/Secret/Confirm和允许host的DNS，子进程不持mTLS凭据。JSON行IPC有限读取、拒绝重复顶层字段和未知字段：初始化2MiB、请求128KiB、回复4MiB，回复预算覆盖64×8192值最坏JSON转义。仅数值样本进入父进程，限制2000个唯一slot；完成还需最后可信Confirm.complete及事务/失败/样本/回执数吻合。父进程独立裁剪RPC期限至租约期限。

启动前先claim，复用Supervisor硬TTL/lifeline/进程组清理；控制取消关闭私有socket并停组，重领同fence拒绝。正常EOF等待Supervisor退出确认，避免关闭lifeline抢先把已完成工作误判停止。Worker只继承PTS_RUNNER_DATASET_DSN，其他PTS控制配置剔除；普通系统环境保留。尚未接正式Runner会话/指标/公开API。

6种真实独立Supervisor/GoWorker/隔离Python/HTTP生命周期场景均有race通过记录：正常、行失败继续、未知ACK、Secret、取消和TTL；正常最终2.983秒，其他5例6.576秒，父期限裁剪后TTL复测3.049秒。参数读取在这些生命周期用例中被夹具替换，不能称PG整链；PG只读实际行读取见上节。最坏Secret编码帧及非法IPC用例1.501秒，父期限单例1.019秒；旧Supervisor正常/失败/硬TTL消费方2.949秒。首次编译夹具误用Python Timestamp方法，改用Go timestamppb.New后实际执行通过。一次选择器只匹配IPC例，已按正确子例选择器运行全部生命周期，未把空范围算通过。Go vet/build/diff通过。日志.local/delivery/d09-worker。

## 串行数值指标封装

新增私有serial_metrics与Go调用，复用v2 Recorder/RunnerSpool，workload_id=http-serial；按事务ordinal×步骤数的slot校验连续尝试，普通失败后只允许下一事务，拒绝缺步/重复/失败后继续本行。完整标记需全部事务结束且summary事务数/失败数/步骤数逐项吻合；失败事务可完整结束但不等于PASS。未完整则mark_incomplete，未发出的失败只计dropped，不虚构sent/完成/耗时。样本最多2000、封装2MiB、时间窗口120秒，持久载荷只含数值/既有维度，不含全文计划、运行时行/响应/鉴权。交通租约结束后允许有界本地封装，不延长发流期限。

18个新增Python用例有通过记录（17例0.96秒，租约结束后封装1例0.50秒），包括真实SQLite幂等/数值守恒、失败跳步、缺口/错误summary拒绝。共享参数命令校验提取为无DB函数，旧16个参数输入消费方通过1.00秒。真实Go→隔离安装wheel→SQLite完整/失败行/部分三子例race通过3.161秒；首轮夹具沿用旧dataset_id/version被完整计划绑定正确拒绝，修正测试引用后仅复测该组。诊断代码已移除，未放宽生产校验。统一修正其他串行Go夹具的固定引用，IPC summary追加JSON标签后真实Worker正向消费方race通过2.767秒。Ruff/格式、Go vet/build、wheel/sdist、diff通过。日志.local/delivery/d09-metrics。

生产控制会话/结果API/公开串行入口和完整PG/CH整链尚未接通，D09仍未完成。

## 显式串行控制流路由

内部followCommands新增可选串行处理器；原调用与能力序列不变。显式串行处理器要求published前置开关，自动声明dataset/stop/formal/published/serial能力，可选Secret能力。新serial_plan只路由至该处理器，混合新旧格式拒绝，依旧用handleDatasetCommand建立租约期限；接入后台reconcile与接收协程，控制流消失会取消正在执行的串行处理器。尚未开放生产CLI或公开串行任务。

真实mTLS新增5个路由子场景和1个前置配置组race通过1.151秒，涵盖ACK、Secret能力、混合格式/非法区间拒绝、断流取消及nil/重复处理器/缺前置开关拒绝；旧客户端默认拒绝新/混合格式两子例race通过1.081秒。Go vet/build/diff通过。日志.local/delivery/d09-routing。这里的处理器是测试回调，尚非完整PG/Worker/指标整链。

## 本地运行状态与停止证据

新增私有runSerialPreparedPlan，先成功领取全新claim再注册本地run，随后启动已领取Worker。旧/未知claim立即拒绝，不创造运行或停止确认。只有Supervisor/Worker退出并完成数值指标封装后才关闭run.done和更新terminal；全部事务确实结束才设置参数耗尽。普通失败行全部结束仍是引擎Completed，任务FAIL由PG失败回执决定；控制失败/取消不标耗尽，指标部分记录保持incomplete。拆出私有superviseClaimedSerialRows以免二次领取，启动前再次检查上下文。

6个新增真实独立Worker/HTTP/SQLite生命周期子例race通过9.477秒：正常、失败行、丢ACK、Secret、取消、未知旧claim。测试检查实际请求数、durable metric完整性、停止确认与耗尽，未知claim无流量且ConfirmLeaseStopped明确ErrNotFound。参数读取和控制回调在本组仍为夹具，不称PG整链。拆分后的原硬TTL消费者再次通过。Go vet/build/diff通过。日志.local/delivery/d09-lifecycle。生产会话装配/能力探测/公开串行与结果仍待实现。

## 配对运行协议探测

Python参数模块追加无数据访问的--runtime-profile，Supervisor追加serial-runtime-profile，统一标记pts-serial-runtime-v1。Go在3秒共享期限内分别检查配对组件，stdout最多1024字节，超限kill/reap、stderr丢弃；过旧、不匹配或取消拒绝。探测不领取fence、不读取参数连接。下一切片组合会话必须先调用该检查，当前生产CLI仍不声明cap6。

Python无PG访问探测1例通过0.37秒；真实安装wheel与新构建Supervisor的匹配、旧Python、旧Supervisor、输出超限、取消5子例race通过2.923秒，执行目录无claim。Ruff/格式、Go vet/build、wheel/sdist/diff通过。日志.local/delivery/d09-profile。
