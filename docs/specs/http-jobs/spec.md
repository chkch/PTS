# D08 正式 HTTP 任务闭环

D08 拆为 J01 公开任务预留和查询、J02 正式 Runner 已发布任务执行、J03 指标上传和可信完成结果、J04 同机端到端及故障验证。J01 完成不代表 D08 已完成。J02执行与启动入口已完成；J03 M01/M02/M03已完成，M04正式Secret已验证，J04整体同机当前待实现。

## J01 公开任务预留

正式 runtime 可选配置 `PTS_RUN_PLACEMENTS_FILE`，缺省不挂载任务接口。必须同时配置成员文件、PostgreSQL 和持久审批。文件是按项目唯一的数组：`project_id/node_id/resources/ttl_seconds/max_rows`；ttl为5–60s，最多20行，resources沿用资源账本，配置限制64KiB。此阶段支持固定已发布GET/POST请求，与Native执行器共用能力检查。尚不支持的鉴权、Secret、Signer、重试/重定向及传输头在预留前拒绝。后续切片启用能力须补齐实际执行验证。

`PUT /api/v1/projects/{project_id}/runs/{run_id}` 接受 `environment`、`plan:{publication,dataset}` 与可选 `rows`（默认1），只允许本项目operator/admin。鉴权早于正文读取，正文64KiB上限且严格JSON，PRO不接受。publication是原有不可变发布引用，dataset是固定参数配置；不接受调用方提交任意快照、Runner、资源、attempt或额外字段。控制面重建发布快照，现有PostgreSQL事务重新校验当前身份/角色、完整计划摘要、环境及origin审批，原子提交资源、参数行段、完整固定计划和formal_reserved Outbox。资源不足、过期、冲突等返回固定409，缺批准403，资产无效422，依赖不可用503。

成功返回202，内容为run_id/project_id/state/plan_sha256/environment/fencing_token/expires_at/result。固定shard=http、attempt=1。同一活跃run_id及等价请求重试返回原预留，不重复占用行段或发送事件；异内容冲突。关闭或过期后不能用同run_id重新发流，需新ID并满足当前审批。

`GET /api/v1/projects/{project_id}/runs/{run_id}` 允许本项目当前viewer/editor/operator/admin，返回同一脱敏状态；其他项目不可读，未知任务固定404。接口均no-store。state可能为reserved、acknowledged、stop_requested、expired_unconfirmed、stopped、expired。acknowledged仅表示正式命令已确认；stopped仅表示原有可信停流证据。当前result固定pending，J03补齐完成/指标证据前不报告成功。TTL到了但账本未确认停流必须显示expired_unconfirmed，不据此释放租约或重发工作。

J01只提供预留及查询，不自动启动Gateway、Outbox Worker或Runner；没有修改旧Gateway的已发布任务隔离或测试节点门槛。J02必须以显式受信节点能力、固定端点和逐连接重检贯通，不能通过移除门槛使当前接口假装已可执行。客户端应按J02/J03状态确认部署能力后再启用任务入口。

## J02 显式生产已发布执行

Gateway新增published_job_nodes及CLI --published-http-nodes，要求正式计划启用、证书节点显式在清单、客户端同时声明FORMAL_PLAN_V1/PUBLISHED_SNAPSHOT_V1。独立Go FollowPublishedPreparedPlans与pts-runner入口执行多行固定版本请求；原有测试入口与未发布计划入口不扩权。每次连接继续复核原计划、成员、PG审批、租约和固定数字端点。控制流断线取消工作，对账后重连，claim防止同fence重发，Supervisor硬TTL沿用。运行配置/命令见[Runner说明](../../operations/native-runner.md)，证据见[J02验证](../../poc/D08-runner-validation.md)。J03之前result保持pending。

## J03 M01 真实指标密封

生产Runner现在把有限HTTP请求的完整响应观察先密封到执行根目录metrics.sqlite，再报告本地完成。批次身份取原命令project/run/http/attempt，workload固定http，按原行段校验；无URL/正文/Header入队。具体上限和不完整规则见[M01验证](../../poc/D08-metrics-validation.md)。M02上传与M03结果判定完成前，result继续pending；M04正式Secret接入也仍待实现。

## J03 M02 mTLS补传

配置telemetry_endpoint的pts-runner管理固定上传器子进程，复用节点证书、独立遥测端点和原批次键；同步CH写入ACK前不清队列。子进程断开/重启和Runner重启均保留同root队列，原键重放由CH逻辑去重。上传不延长目标租约，也不参与可信停流判定。M03前仍不报告PASS；证据见[上传记录](../../poc/D08-metrics-validation.md)。

## J03 M03 当前执行结果

GET /api/v1/projects/{project_id}/runs/{run_id}/result要求本项目viewer/editor/operator/admin，no-store；未知404、无凭据401、越权403、未配置/依赖不可用/计划损坏固定503。正式runtime按配置注入CH查询。返回既有任务身份、当前state、result/reason、expected_rows，以及脱敏请求计数、duration_count、incomplete、ART、p95桶上下界、水位。result为PENDING/PASS/FAIL/INCONCLUSIVE。正常完成需原PG固定计划及引用/策略一致、原行段全部完成、PG正常停流与耗尽、v2完整指标且无失败；其他证据不齐不得PASS。ACK和仅租约到期都不证明完成。已知真实失败即使部分指标不齐也保留FAIL，不能转成成功。

PUT接受独立于CH报告可用性；活跃GET只读PG。终态GET在正式配置reporter时展示当前结果；旧未配置报告的ASGI测试模式仍保留pending。只/result查询会读取当前CH。元数据读设3秒局部超时，阻塞/错误返回503，不能退回空统计。当前结果动态读取，是执行完成证据，不是性能门禁或不可变历史快照；D12/D13另行实现历史报告与基线/SLO。

## J03 M04 正式Secret

平台placement/provider、Gateway显式节点和Runner runtime_secrets三层选择启用；新cap5与ResolveRuntimeSecrets RPC只扩展协议。原固定发布、节点证书、command/fence/plan digest、当前角色/审批/租约和精确引用集合共同决定授权。每请求取值后再执行原连接检查；值不放入Runner命令、快照、spool或审计。Python只渲染引用及占位符，缺解析器、非法/不完整返回均在发流前拒绝。旧入口继续拒绝，不静默降级。单值8192字节、最多64引用/128头、正int64版本和16KiB控制帧限制在预留前校验。

平台缺Secret或权限返回固定403；未启用有限能力返回422，均不新增资源。Broker仅对内部证书节点开放，拒绝不在原计划的引用、旧fence及已关闭/过期命令。运行时值在mTLS响应和私有进程通道中瞬时注入克隆请求，每请求重新解析，不跨请求缓存。Gateway拥有私有存储及控制面复检权限，Runner保持原数据读取权限。操作与证据见[M04](../../poc/D08-secret-validation.md)。

## J04 真实独立进程验收

公开上传/发布/准入/执行/密封/上传/结果的正常与遥测离线重启两例通过，见[J04证据](../../poc/D08-e2e-validation.md)。运行时当前结果的PASS只证明固定两行请求完整成功，不是性能门禁或完整产品验收。部署需要独立API、Outbox、控制Gateway、遥测Gateway和Runner进程；仅启动API不会自动启动其他服务。
