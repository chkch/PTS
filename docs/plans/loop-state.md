# V1.2 循环检查点

## 当前有效执行计划

当前按用户要求仅使用一台云主机：同机可验证则执行，不具备环境的验收跳过且不计为通过。交付状态与任务顺序以[滚动计划](delivery-readiness.md)为准。

D01/D02/D03/D05/D06/D07 已交付；D04 的 1k 明文三次通过、5k 单次通过但重复失败、1k/100 msg/s 通过，完整 S03 与 Scale 仍未验收。正式 Runner 已迁到 runner/。D06 新增单进程 CLI、真实就绪检查、包内迁移，独立 wheel 与 PG/CH 故障恢复验证通过，见[D06 记录](../poc/D06-runtime-validation.md)。D08 有限 HTTP 单任务纵向闭环已完成，含真实独立进程和离线恢复验证；下一任务 D09 正式串行执行，按步骤 RPC、运行与提取、事务整链拆分。

仍须保持无权不可执行、授权目标明确、租约与停流可信；不开放未经授权的真实目标。完整双主机、指定 Mac/ARM64、集群和 100k/24h 验收仍单列，不把当前同机或 CI 结果当作相应发布/容量证明。

## 已交付事项

- 交付 Foundation 49040617555 双平台脱敏发布证据及 SHA-256 清单，保存从 CI 引擎作业核对的逐例结果。[发布证据](../poc/foundation-49040617555.md)

- S001–S004-B 已合并至 `main`。包含本地资源预检、HTTP 配置解析与安全运行时、数据集解析与唯一分片计划，以及 k6/Locust 冒烟测试和单 API 快照执行。
- S005-A/B 已合并至 `main`。包含 Go Native Executor 的本地 TTL 与停流原型，以及固定延迟桶、批次键和保守水位契约。
- S005-C 已合并至 `main`。PostgreSQL 原子预留宿主与节点额度、唯一数据行段和账户租约，并持久化 fencing、账户隔离状态与 Outbox 事件。[PR #7](https://github.com/chkch/PTS/pull/7)
- S005-D 已合并至 `main`。Telemetry Ingest 接收 JSON/gzip 批次，ClickHouse 同步写入成功后返回 ACK，查询按逻辑批次键去重并检测同键异内容。[PR #8](https://github.com/chkch/PTS/pull/8)
- S005-E 交付 Runner 指标上传与 SQLite 持久化队列。按批次数与正文大小限制积压，校验 ACK 后逐批清理，重启时保留原键补传。[S005-E 规格](../specs/005e-runner-spool/spec.md) · [PR #9](https://github.com/chkch/PTS/pull/9)
- S005-F 交付预置节点的持久注册、未关闭租约查询，以及 Native Runner 和 PostgreSQL 的可信停流对账接口。旧 token 被拒绝，重复确认只关闭一次。重启后缺失本地停流证据时保留租约。[S005-F 规格](../specs/005f-runner-reconciliation/spec.md) · [PR #10](https://github.com/chkch/PTS/pull/10)
- S005-G 交付 PostgreSQL Outbox 内部投递接口。并发消费者可分别领取事件，失败后延迟重试。消费写入和完成标记原子提交，已完成事件不会再次投递。预留失效后丢弃，关闭通知保留原 attempt 和 fencing token。[S005-G 规格](../specs/005g-postgres-outbox/spec.md) · [PR #11](https://github.com/chkch/PTS/pull/11)
- S005-H 交付 Runner mTLS Gateway 和 Go 对账客户端。Gateway 将已验证客户端证书绑定到预置节点，支持注册、分页查询未关闭租约及幂等停流确认。Runner 重连时只确认本地 Executor 已证实停流的租约。[S005-H 规格](../specs/005h-runner-grpc/spec.md) · [PR #12](https://github.com/chkch/PTS/pull/12)
- S005-I 交付 PostgreSQL Outbox 后台 Worker 和持久 Runner 命令。旧事件可迁移，命令和事件完成标记原子提交，重启后未 ACK 命令仍可读取。租约失效后过滤旧预留，关闭通知保留原 attempt 和 fencing token。[S005-I 规格](../specs/005i-runner-commands/spec.md) · [PR #13](https://github.com/chkch/PTS/pull/13)
- S005-J 交付 mTLS Runner 双向控制流。按节点发送持久租约通知，逐条确认并在断线后重放未确认命令。Go Runner 每次接入前重新对账，关闭通知只停止原 fencing token 的本地任务。[S005-J 规格](../specs/005j-runner-control-stream/spec.md) · [PR #14](https://github.com/chkch/PTS/pull/14)
- S005-K 交付独立 mTLS 遥测端点和 SQLite 上传 Worker。按证书节点验证新旧租约 attempt，整批授权后同步写入 ClickHouse，收到有效 ACK 才清理本地队列。暂时故障有界退避，重连按原键补传。[S005-K 规格](../specs/005k-telemetry-upload/spec.md) · [PR #15](https://github.com/chkch/PTS/pull/15)
- S005-L 将 k6 和 Locust 的有限 HTTP 快照请求指标接入 S005-B 固定桶与 SQLite 队列。记录请求发起、应用断言结果、超时和微秒耗时，损坏或缺失样本标记不完整。[S005-L 规格](../specs/005l-engine-metrics/spec.md) · [PR #16](https://github.com/chkch/PTS/pull/16)
- S005-M 交付可信 Native Executor 监督模式。启用后监督程序在 Runner 崩溃时清理私有进程组，保留启动错误、正常退出码和本地 TTL。新 Executor 继续保留缺少停流证据的旧租约。[S005-M 规格](../specs/005m-native-supervisor/spec.md) · [PR #17](https://github.com/chkch/PTS/pull/17)
- S005-N 交付离线 Runner CA 签发工具。管理员批准 CSR 后签发短期客户端证书和节点指纹绑定，控制与遥测 Gateway 可按现有配置接入并轮换证书。[S005-N 规格](../specs/005n-runner-ca/spec.md) · [签发和轮换](../specs/005n-runner-ca/operations.md) · [PR #18](https://github.com/chkch/PTS/pull/18)
- S005-O 交付 Native 停流部署回归。Native Executor 可接收 PostgreSQL 首发 revision 0，并在 TTL 截止时直接强停进程组。PostgreSQL CI 运行离线签发、mTLS 控制流和监督进程的联调用例。[S005-O 规格](../specs/005o-deployment-ttl/spec.md)
- S005-P 交付 ClickHouse 过载恢复、90 天接收时间 TTL 和已知样本的精度回归。修复分位最近秩的浮点舍入错误。[S005-P 规格](../specs/005p-clickhouse-validation/spec.md)
- S005-Q 将双向 TCP 黑洞故障注入纳入 PostgreSQL 部署回归。覆盖 Native 本地 TTL、旧 attempt 隔离、链路恢复后的停流确认及 fencing token 递增。[S005-Q 规格](../specs/005q-control-blackhole/spec.md)
- S005-R 将 Runner 暂停和恢复用例纳入 PostgreSQL 部署回归，覆盖截止时的进程状态、恢复前旧租约隔离、恢复后对账及 fencing token 递增。[S005-R 规格](../specs/005r-runner-pause/spec.md)
- S005-S 交付 Native 独立监督进程硬 TTL，并在监督进程确认后提交续租。Runner 与监督进程须成对重新构建并部署。[S005-S 规格](../specs/005s-supervisor-ttl/spec.md)
- S005-T 将 Linux 内核 TCP 丢包纳入 PostgreSQL 部署回归，覆盖 Native 硬 TTL、旧 attempt 隔离及恢复对账。[S005-T 规格](../specs/005t-kernel-packet-loss/spec.md)

- S003-B 交付本地 Reader 的可设种子随机取行。每轮在已分配范围内逐行无重复，可复现读取顺序，并沿用耗尽和显式循环策略。[随机取行规格](../specs/003b-seeded-row-order/spec.md)

- S003-B 交付同项目 CSV/JSONL 多文件组合。支持按基准行对齐和显式循环，以及按键关联的重复键、缺失键策略。组合数据集沿用现有分片、随机取行和快照参数映射。[多文件关系规格](../specs/003b-dataset-relations/spec.md)

- S003-B 交付 CSV/JSONL 上传服务入口和 SQLite 不可变版本存储。按项目和版本查询元数据，按完整引用校验并读取文件。组合结果按精确源版本生成，持久化后可供分片读取。[版本存储规格](../specs/003b-dataset-versions/spec.md)

- S005-U 交付单机容器部署回归。以独立容器运行 Native Runner、mTLS Gateway 和 PostgreSQL，覆盖正常停流、Gateway 重启、Runner 网络分区和恢复对账。[S005-U 规格](../specs/005u-container-deployment/spec.md)

- S003-B 交付 P04 FastAPI 参数文件上传路由。接入可信项目写入授权依赖和不可变版本存储，限制 CSV/JSONL 正文大小，返回含固定引用的版本元数据。[上传规格](../specs/003b-dataset-http-upload/spec.md)

- S005-V 交付单机跨主机拓扑模拟。独立控制网段经透明 TCP 转发接入 mTLS Gateway，独立负载网段记录双 Runner 的发流顺序。覆盖静默分区、停流对账、跨节点接管和整容器退出后重接入。[S005-V 规格](../specs/005v-routed-container-partition/spec.md)

- S003-B 交付 P04 控制面参数文件接入。按项目授权服务账号写入，返回可序列化的固定数据集执行配置，供执行准备侧按分配区间打开参数 Reader。[控制面规格](../specs/003b-dataset-execution-config/spec.md)

- P04 交付 PostgreSQL 不可变参数文件版本存储。多个控制面副本共享已提交版本，精确重试返回同一元数据，并发冲突保留首个成功版本。执行准备可在另一副本按固定引用读取旧行。[跨副本存储规格](../specs/003b-dataset-replica-storage/spec.md)

- B01 交付 P04 项目成员角色授权。按项目区分参数上传和固定版本执行配置权限，拒绝越权请求后才处理获准请求的正文。支持与旧服务账号授权并行部署。[项目角色规格](../specs/b01-p04-project-rbac/spec.md)

- P04 交付固定参数版本的内部调度准备。按授权项目核对 attempt 和固定引用，在 PostgreSQL 中原子预留唯一行段、节点额度及可选账户，生成绑定节点和 fencing token 的 Runner 输入。重复请求沿用原行段，已关闭或过期的 attempt 被拒绝。[调度准备规格](../specs/p04-dataset-scheduling/spec.md)

- P04 交付 Runner 输入持久化。固定引用、行段和策略与 S005 预留及 Outbox 同事务保存。内部命令可按节点和 fencing token 重放，过期时过滤，关闭通知保留原 token。现有 mTLS 控制流继续投递普通通知。[持久投递规格](../specs/p04-durable-runner-input/spec.md)

- S005-W 交付云端独立主机模拟与复现脚本。双 Runner、Gateway、PostgreSQL、中继和目标运行在独立容器中，数据库、控制链路和负载分网。回归覆盖控制分区叠加 Go Runner 暂停、硬 TTL 停流、跨节点接管和容器强杀后旧租约隔离。[模拟规格](../specs/005w-cloud-host-simulation/spec.md)

- S005-X 交付云端混合分片调度回归，并接入 PostgreSQL CI。覆盖不同分片并行、同分片对账后接管、固定数据集行段隔离和容器强杀后的旧租约隔离。[混合分片规格](../specs/005x-mixed-shard-scheduling/spec.md)

- P04 交付 Runner mTLS 参数命令投递。Go Runner 按控制流声明能力，接收固定版本、行段和读取策略，重连可重放未确认命令。旧 Runner 继续接收普通预留和关闭通知。[投递规格](../specs/p04-runner-command-delivery/spec.md)

- P04 交付 Go Native 参数执行准备。按固定版本和两个摘要读取 PostgreSQL 中的参数文件，只交付已分配行段。支持任意精度种子的随机顺序、耗尽动作和同进程 mTLS 重放时保留游标。[执行准备规格](../specs/p04-native-dataset-preparation/spec.md)

- P04 将固定参数行经标准输入交付受监督的 Go Native 工作负载，运行结果保留 `stop_run` 或 `stop_chain` 耗尽动作。未确认命令重放沿用工作负载及游标。Runner 进程重启后使用原节点执行根目录，拒绝再次启动已领取的 fencing token。[工作负载规格](../specs/p04-native-dataset-workload/spec.md)

- P04 将 Native 参数耗尽接入调度与停流对账。`stop_run` 停止本 run 的各分片，`stop_chain` 停止同一项目内本次链执行的各 run。其他租约在证实停流或超过 TTL 加回收缓冲后关闭，账户进入既有隔离流程。[耗尽对账规格](../specs/p04-native-exhaustion-reconciliation/spec.md)

- B01 交付项目成员列表、角色授予与撤销，以及项目审计分页。管理员管理已登记身份的项目权限。普通成员的 P04 授权跨副本读取 PostgreSQL 中的角色变更，历史撤销记录在移除项目管理员后仍有效。[成员管理与审计规格](../specs/b01-project-membership-audit/spec.md)

- B01 交付项目执行授权检查。操作员或管理员须匹配项目、环境、固定计划摘要和完整目标集合。各环境均需运维显式审批，PRO 禁用。[执行授权规格](../specs/b01-execution-authorization/spec.md)

- B01 交付 P04 固定计划准入。服务端从单个不可变 HTTP 快照和固定参数配置计算计划摘要，从快照推导目标 origin。PostgreSQL 在成员变更锁内重检角色并持久记录审批判定。项目管理员可分页查询脱敏审计。[准入规格](../specs/b01-p04-plan-admission/spec.md)

- B01 / P04 将完整固定计划和发起成员绑定到租约 fencing token。预留与命令暂存分别重检当前角色和 PostgreSQL 审批，并在写入事务内记录脱敏审计。正式命令可在内部按节点重放，当前 mTLS 流保持隔离。[正式预留规格](../specs/b01-p04-plan-reservation/spec.md)

- B01 / P04 交付 Go Runner 的固定 origin 和 IP/端口连接检查。每次拨号前重新解析并固定已批准的数字地址，拒绝重定向。PostgreSQL 内部重检按节点、命令和 fencing token 校验暂存计划、当前成员权限、审批和租约，并记录连接阶段审计。[连接重检规格](../specs/b01-p04-runner-target-recheck/spec.md) · [PR #47](https://github.com/chkch/PTS/pull/47)

- B01 / P04 交付正式计划的 mTLS 投递和独立 ACK。启用的 Gateway 向声明能力的节点发送固定快照和分片输入。Go Runner 使用本地可信端点表，按证书节点、命令、fencing token 和计划摘要逐连接重检；同一执行目录内的已领取命令重放时跳过再次执行。[正式投递规格](../specs/b01-p04-formal-runner-control/spec.md)

- B01 / P04 交付正式 Runner 回调的固定快照渲染。按快照与计划摘要、项目和规范 origin 校验命令，从 PostgreSQL 固定版本读取已分配行段，准备有限的 GET 或 POST 请求及耗尽策略。请求使用已有逐连接授权和快照超时。[渲染规格](../specs/b01-p04-pinned-plan-rendering/spec.md)

- B01 / P04 交付正式 Runner 工作负载生命周期。Runner 执行固定计划时保留逐连接授权，在等待 ACK 期间按租约停流标志取消工作，并对账完成、耗尽和故障。重启沿用原执行目录，旧 fencing token 的领取记录阻止再次发流。[生命周期规格](../specs/b01-p04-formal-runner-lifecycle/spec.md)

- P15 / P16 交付跨主机脱敏证据清单和离线预检入口，覆盖部署版本、独立主机与拓扑、授权目标、正常停流与硬截止、重连对账和旧 token 隔离。指定部署的齐全清单进入人工复核，单机模拟留作对照。[跨主机脱敏清单与离线预检](../specs/p15-p16-offline-evidence/spec.md)

- B02 交付项目授权的 URL/cURL 请求草稿 REST 入口。解析 HTTP(S) URL 和有限 cURL 语法，返回现有 S002 请求与 API 层配置。拒绝文件读取、Shell 语法和明文敏感 Header，错误仅返回固定码。[草稿规格](../specs/b02-http-request-draft/spec.md)

- B02 交付项目授权的受控 HTTP 单请求调试 REST 入口。复用 URL/cURL 草稿和 S002 渲染，由服务端为项目固定回环 Mock 的端口、路径及命名空间。结果仅返回方法、HTTP 状态和耗时。[调试规格](../specs/b02-controlled-http-debug/spec.md)

- B02 交付项目授权的草稿编辑入口。导入结果可直接编辑并往返提交，敏感 Header 只保留固定版本的 S002 SecretRef。编辑在内存中完成。本条随对应 PR 合入 `main` 后生效。[编辑规格](../specs/b02-http-draft-edit/spec.md)

- B02 在受控单请求调试入口接入可选状态码等值断言。对于收到的 HTTP 响应，结果摘要返回断言布尔值。非法配置在连接前以 422 拒绝，传输失败或超时仍使用固定的 502 或 504。[断言规格](../specs/b02-controlled-http-debug/spec.md#响应断言)

- B02 草稿资产由 #59 合入 `main`。项目内按请求标识与固定版本保存和读取，支持 SQLite 与 PostgreSQL，同键异内容返回冲突，敏感头仅保留固定版本引用。[草稿资产保存与固定版本读取](../specs/b02-http-draft-assets/spec.md)

- B02 固定 HTTP API 版本发布由 #60 合入 `main`（`9685587`）。按项目、请求标识、版本与摘要发布不可变引用。[发布契约](../specs/b02-http-asset-publication/spec.md)

- B02 已发布引用只读解析由 #61 合入 `main`（`297d79b`）。本轮接入项目授权的 S002 快照生成，基于同一份已核验草稿解析，并将项目、请求、固定版本和内容摘要纳入快照摘要。[快照规格](../specs/b02-http-published-snapshot/spec.md)

- B01 / B02 在固定计划准入入口接入已发布 HTTP API 引用。控制面按项目从存储生成固定 S002 快照，将发布引用、快照和固定数据集纳入现有 B01 审批摘要。[已发布 API 准入规格](../specs/b01-p04-plan-admission/spec.md#已发布-http-api)

- B02 将已发布 HTTP API 接入正式预留。PostgreSQL 租约事务从固定引用生成 S002 快照，按原计划摘要重检审批，并将完整计划绑定到 fencing token。[发布快照预留规格](../specs/b01-p04-plan-reservation/spec.md#已发布-http-api-的正式预留)

- B02 将已发布固定快照暂存为正式命令。按原 fencing token 校验完整计划、发布标识和两个摘要，并重检项目角色与原环境、计划摘要和完整 origin 集合的审批。可信内部读取按节点隔离，现有 Gateway 投递查询及连接重检继续隔离发布快照。[已发布 API 的正式命令暂存](../specs/b01-p04-plan-reservation/spec.md#已发布-http-api-的正式命令暂存)

- B02 交付[已发布固定快照的受控 Gateway mTLS 投递](../specs/b02-published-runner-delivery/spec.md)。仅向显式配置、证书绑定且声明匹配能力的测试节点发送原发布引用、快照摘要和计划摘要。发送前重检成员角色、原审批及有效租约，沿用正式命令的 ACK 和重放。

- B02 交付[已发布固定快照的纯渲染](../specs/b01-p04-pinned-plan-rendering/spec.md#已发布固定快照的纯渲染)。校验发布引用、快照与原计划摘要及分片，继续使用 S002 渲染和既有固定版本 Reader。

- B02 交付[固定发布命令的逐连接授权](../specs/b02-published-connection-recheck/spec.md)。Gateway 按证书节点和显式测试节点配置重检已暂存命令。PostgreSQL 在原项目和租约锁内重新判定原计划、快照、成员角色与目标审批。

- B02 交付[Go Runner 固定发布命令接收与拒绝](../specs/b02-go-published-command-receipt/spec.md)。测试节点和 Runner 版本必须显式匹配，已发布计划通过固定引用、租约、快照与计划摘要校验后只回 ACK。既有正式控制流在创建本地领取记录前拒绝发布快照。

- B02 使用现有 `FollowPreparedPlans`、Go 监督进程和逐连接授权验证[固定发布快照同机单请求闭环](../specs/b02-published-loopback-workload/spec.md)。工作负载入口由 Go 集成测试固定身份、命令、租约及唯一回环 Mock。

- P02 交付控制面 `/http-request-debug` 浏览器入口。复用项目授权的 URL/cURL 导入和受控单请求调试，显示导入方法及状态码断言结果。[浏览器规格](../specs/p02-browser-http-debug/spec.md)

- B02 在 `/http-request-debug` 接入项目内草稿保存和固定版本读取。页面显示请求方法、固定版本及内容摘要，沿用项目编辑授权和不可变版本存储。[浏览器草稿版本规格](../specs/b02-browser-http-draft-versions/spec.md)

- B02 在 `/http-request-debug` 接入固定草稿版本发布。页面显示待发布引用，核对摘要后才可提交。修改选择或重新导入会清除确认，发布复用项目编辑权限与不可变记录。[浏览器发布规格](../specs/b02-browser-http-publication/spec.md)

- B02 在 `/http-request-debug` 接入已发布固定引用的只读查询。按项目、请求 ID、固定版本和已核对摘要调用 #61 的控制面 GET。查询复用项目编辑权限，仅显示发布引用。[浏览器只读查询规格](../specs/b02-browser-http-publication-readback/spec.md)

- B03 交付项目内串行 HTTP 场景草稿校验。控制面复用 B02 的项目编辑权限和已发布引用解析，按提交顺序返回核验后的固定版本与摘要。[串行草稿规格](../specs/b03-serial-http-scenario-draft/spec.md)

- B03 交付同项目的串行 HTTP 场景草稿固定版本 PUT 和 GET。保存复用 #75 的校验，并按原顺序持久化每步发布的项目、请求、版本与摘要。SQLite 和 PostgreSQL 支持精确重试及同键冲突保护。PostgreSQL 使用迁移 `0015_http_scenario_drafts`。[保存与读取规格](../specs/b03-serial-http-scenario-draft/spec.md#保存与固定版本读取)

- B03 交付项目内串行场景草稿编辑页 `/projects/{project_id}/http-scenario-drafts`。按请求 ID、精确版本和摘要核验并添加已发布引用，支持重复、调序、移除及固定版本保存。刷新后页面保留场景定位，重新提供授权可读回原版本及摘要。[浏览器规格](../specs/b03-serial-http-scenario-draft/spec.md#项目内浏览器编辑)

- B03 将串行步骤的 `on_failure` 固定到场景草稿版本。缺省时使用 V1.2 的 `stop_transaction`，其他值返回 422。历史版本读回时补齐默认值，等价重试返回原摘要。[失败策略契约](../specs/b03-serial-http-scenario-draft/spec.md#串行步骤失败策略)

- B03 交付项目编辑者可读的固定串行草稿离线快照。按草稿标识、固定版本和原摘要读取，逐步生成 B02 发布快照，保留顺序、重复步骤及失败策略。外层摘要覆盖整个场景快照。[快照契约](../specs/b03-serial-http-scenario-draft/spec.md#固定草稿离线快照)

- B03 交付[串行步骤变量声明与引用](../specs/b03-serial-http-scenario-draft/spec.md#串行步骤变量声明与引用)的离线校验。控制面校验、保存、读回及固定快照保留有效映射。未定义、自引用和前向引用按步骤顺序拒绝，历史无变量草稿与快照沿用原摘要。

- B03 交付[从合成前序响应准备下一串行步骤](../specs/b03-serial-http-scenario-draft/spec.md#离线准备下一串行步骤)。固定快照按步骤顺序读取成功的前序响应，沿用声明和引用，把取出的 JSON 值绑定到下一步临时参数。前序失败、提取失败或缺值均阻止后续准备。

- B03 交付[离线请求查询参数绑定](../specs/b03-serial-http-scenario-draft/spec.md#离线请求查询参数绑定)。调用方显式将步骤参数映射到固定发布请求中唯一的 query 键，复用 S002 的标量转换与编码。绑定仅影响本次请求准备的 query 值。

- B03 将 [query 绑定声明固定到串行场景步骤版本](../specs/b03-serial-http-scenario-draft/spec.md#固定步骤绑定声明)。校验、保存、读回及离线快照沿用前序变量引用和唯一 query 键校验。离线准备使用固定声明，历史无声明步骤仍接受调用方映射。

- B03 补齐[固定快照两步离线验收](../specs/b03-serial-http-scenario-draft/spec.md#固定快照两步离线验收)。现有准备入口已自动消费固定绑定，沿用两段准备和 S002 编码。

- B03 交付[固定步骤离线状态码断言](../specs/b03-serial-http-scenario-draft/spec.md#固定步骤离线状态码断言)。匹配的合成 HTTP 状态允许既有变量交接，状态缺失、无效或不匹配时在提取前按原失败策略停止。

- B03 交付[固定步骤离线 JSON 正文断言](../specs/b03-serial-http-scenario-draft/spec.md#固定步骤离线-json-正文断言)。每个固定步骤可声明一条对象字段路径与标量预期值，沿用状态判定、严格 JSON 解析和对象字段遍历。断言通过后才提取变量。

- P05 增加[四步进程内合成回归](../../tests/integration/test_http_draft_assets.py#L1701)。按固定快照准备登录、下单、查询和撤单，沿用状态码、JSON 正文断言和 query 绑定传递合成 token 与订单 ID。每一步的失败都阻止后续准备，末步断言失败时也不会报告完成。

- P05 交付[固定步骤离线 JSON 请求正文绑定](../specs/b03-serial-http-scenario-draft/spec.md#固定步骤离线-json-请求正文绑定)。从前序合成响应提取标量，按固定声明交给 S002 准备单个已发布顶层 JSON 字段，保留原快照和历史场景。

- P05 交付[固定步骤离线合成 Bearer 绑定](../specs/b03-serial-http-scenario-draft/spec.md#固定步骤离线合成-bearer-绑定)。固定快照只声明前序变量名称。离线入口核对唯一的公开合成值，再为保留测试 origin 准备临时 Authorization 头。

- P05 交付[固定串行快照执行准入](../specs/b03-serial-http-scenario-draft/spec.md#固定串行快照执行准入)。控制面按已保存的固定版本重建快照，复用项目角色、当前 PostgreSQL 执行审批、完整目标 origin 匹配和准入审计。

- P05 增加[串行步间重新准入回归](../specs/b03-serial-http-scenario-draft/spec.md#串行步间重新准入)。经真实控制面复查同一固定快照的现行审批，并验证首步在进程内返回 200 后，撤销当前审批会阻止次步调度。

- P05 定义[串行命令绑定契约](../specs/b03-serial-http-scenario-draft/spec.md#串行命令绑定契约)。完整串行摘要与步骤序号及步骤摘要须共同绑定证书节点、命令和当前 fencing token。既有单快照边界增加拒绝回归。

- P05 交付 [PostgreSQL 内部步骤身份](../specs/b03-serial-http-scenario-draft/spec.md#postgresql-内部步骤身份)。租约存储从固定场景版本推导完整计划摘要、步骤序号和步骤摘要，将身份绑定到现有暂存命令、节点和当前 fencing token。读取时重新推导并按原成员重检单快照和完整场景审批。

- S005-B 交付指标 schema v2 与 SLO 阈值精确计数。Recorder 只写 `histogram_schema=2` 的对数桶，边界为 `ceil(100×1.05^i)`，另设下限以下桶和溢出桶。每个 metric point 带 `slo_counts`，按冻结的 SLO 阈值顺序累计不超过阈值的样本数。不同 schema 或不同阈值列表的批次不合并；`Aggregate.judge` 按精确计数判定绝对阈值，其余按分位区间判定，跨限为 INCONCLUSIVE。schema v1 只用于读取历史数据。[S005-B 规格](../specs/005b-metrics-contract/spec.md)

- S005-L 将冻结的 SLO 阈值接入双引擎快照入口。`SnapshotTelemetry.slo_thresholds_us` 交给 Recorder 累计 `slo_counts`，阈值非法时在启动引擎前拒绝。[S005-L 规格](../specs/005l-engine-metrics/spec.md)

- S005-P 在 schema v2 上执行 P05。真实 ClickHouse 上 `slo_counts` 与原始样本逐阈值一致，P50/P95/P99 区间覆盖最近秩真值，门禁的限内、限外和跨限样本依次判为 PASS、FAIL 和 INCONCLUSIVE。[S005-P 验证](../specs/005p-clickhouse-validation/tasks.md)

- P18 的区间宽度口径于 2026-12-15 确认为不超过 5% 加至多 1 微秒，基线 ADR 24、8.2、P18、L03、追踪矩阵和 005b/005p 规格已同步。

- S004-C 交付 k6 固定到达率本机负载入口。`LoadSpec` 按本地配额限制 500 RPS 和 120 秒，引擎样本按秒封窗为 schema v2 批次，`judge_load` 以 Mock 计数为独立依据给出 PASS、FAIL 或 INCONCLUSIVE，`run_load` 记录引擎的 CPU 时间和最大 RSS。[S004-C 规格](../specs/004c-fixed-rate-load/spec.md)

- S006-A 交付 Go WS Mock 和 WS 连接、消息控制入口。Mock 按 namespace 隔离，提供登录订阅、按连接序号的应答、Ping/Pong、缺失、重复和服务端断开故障及 ground truth；`WsSpec` 按本地配额限制 1000 个连接、1000 msg/s 和 120 秒，`judge_ws` 以 Mock 计数为独立依据判定。[S006-A 规格](../specs/006a-ws-mock-connections/spec.md)

## 验证结果

- 核对 #54 main 的 Linux/macOS 两组冒烟门槛及每平台 16 条用例结果，读回保存文件并验证 SHA-256 和仓库引用。#50 和 #53 的等效冒烟归档已跳过。[发布证据](../poc/foundation-49040617555.md)

- 双数据库本地回归通过 379 项 Python 测试，其中 PostgreSQL 17.12 集成用例 16 项、ClickHouse 25.8.1.5101 集成用例 8 项。Ruff 和 Python 构建通过。[S005-C 验证](../poc/S005C-validation.md) · [S005-D 验证](../poc/S005D-validation.md)
- 合并前 GitHub CI 全部通过，PR #7 为 5 项，PR #8 为 6 项，覆盖 Linux/macOS Python、引擎冒烟回归以及相应数据库集成。[PR #7 检查](https://github.com/chkch/PTS/pull/7/checks) · [PR #8 检查](https://github.com/chkch/PTS/pull/8/checks)
- S005-E 本地通过 367 项无需外部数据库的 Python 测试、9 项 ClickHouse 25.8.1.5101 集成测试，以及 Ruff 和 Python 构建。ClickHouse 验证覆盖写入后丢 ACK、重启补传和报表去重。
- S005-F 本地通过 386 项 Python 测试，其中 PostgreSQL 17.12 集成用例 19 项，覆盖旧账本升级、跨节点与旧 token 拒绝、并发确认及重启对账。Ruff、Python 构建、Go 竞态测试和 k6/Locust 冒烟及快照回归通过。
- S005-G 本地通过 PostgreSQL 17.12 集成测试 27 项，新增 8 项覆盖旧事件迁移、并发领取、失败重试、事务回滚和租约重验。Ruff 和 Python 构建通过。
- S005-H 本地通过 395 项 Python 测试，其中 PostgreSQL 17.12 集成用例 28 项。mTLS 回归覆盖错误 CA、未映射证书、身份冒用、分页、错节点和旧 token 拒绝及重复确认。Go 竞态测试、Ruff 和 Python 构建通过。Go → Python Gateway → PostgreSQL 互操作和 GitHub CI 6 项检查通过。
- S005-I 本地双数据库回归通过 407 项 Python 测试，其中 PostgreSQL 17.12 集成用例 31 项、ClickHouse 25.8.1.5101 集成用例 9 项。新增 3 项覆盖旧账本升级、并发投递、重启重读、节点隔离和失效通知过滤。Go 竞态测试、Ruff、Python 构建及 GitHub CI 6 项检查通过。
- S005-J 本地双数据库回归通过 408 项 Python 测试，其中 PostgreSQL 集成用例 32 项、ClickHouse 集成用例 9 项。Go 竞态测试、Go ↔ Python Gateway ↔ PostgreSQL 双向控制互操作、Ruff、Python 构建、k6/Locust 冒烟及快照回归和 GitHub CI 6 项检查通过。
- S005-K 本地双数据库回归通过 410 项 Python 测试，新增双库 mTLS 与丢 ACK 补传测试和有界退避测试。Go 竞态测试、Ruff、Python 构建及 GitHub CI 6 项检查通过。
- S005-L 本地双数据库回归通过 411 项 Python 测试。真实 k6/Locust 8 个快照场景通过计数、断言、直方图、作用域和凭据检查，两引擎各通过 1 次独立超时验证。Go 竞态测试、Ruff、Python 构建及 GitHub CI 6 项检查通过。
- S005-M 本地 Go 竞态测试通过，覆盖启动失败、自然退出后清理组内后代、TTL 和 SIGKILL 终止 Runner。重启后仍拒绝无本地停流证据的确认。双数据库回归 411 项、Ruff 和 Python 构建通过。
- S005-N 在 Linux AMD64 通过 Go Native Executor 竞态测试和本机双 Gateway mTLS 验证。控制注册和遥测上传均通过，冒用节点和移除指纹后的旧证书均被拒绝。Python 本地 369 项通过，42 项数据库用例跳过，Ruff 和 Python 构建通过。GitHub CI 六项最终全部通过。[验证记录](../specs/005n-runner-ca/tasks.md) · [PR #18 检查](https://github.com/chkch/PTS/pull/18/checks)
- S005-O 在 Linux AMD64 实测正常停流并确认 0.247 秒、Gateway 中断时在截止后 5 毫秒完成清理、Runner SIGKILL 后 0.134 秒清理进程组。双数据库回归 412 项、Go 竞态测试、Ruff 和 Python 构建通过。[验证记录](../specs/005o-deployment-ttl/tasks.md)
- S005-P 在 Linux AMD64 实测 ClickHouse 拒写后 Runner 按原键补传，报表计数准确。后台 TTL 清理过期数据片并保留未过期批次。1,200 个已知样本计数误差为 0%，P50、P95、P99 的桶上界估计误差为 2.04%、2.56%、2.04%。宽桶样本 P96 的上界误差为 138.10%。双数据库回归 417 项通过。[验证记录](../specs/005p-clickhouse-validation/tasks.md)
- S005-Q 在 Linux AMD64 实测静默断联后，工作负载和子进程在 8 秒租约截止后 5 毫秒完成清理。双数据库回归 417 项、Go 竞态测试、Ruff、Python 构建和 k6/Locust 冒烟及快照回归通过。[S005-Q 验证](../specs/005q-control-blackhole/tasks.md)
- S005-R 在 Linux AMD64 实测 Runner 暂停时，工作负载和子进程在 8 秒租约截止后 511 毫秒仍存活。旧租约拒绝替代 attempt。恢复后约 10 毫秒完成清理，对账只产生一条关闭事件。Python 本地 405 项通过，12 项 ClickHouse 相关用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。[S005-R 验证](../specs/005r-runner-pause/tasks.md)
- S005-S 在 Linux AMD64 确认 Runner 暂停时，首发租约截止后 500 毫秒进程组已停止。已确认续租越过旧截止并在新截止停流。恢复前账本隔离旧 attempt，恢复后只关闭一次旧租约。[S005-S 验证](../specs/005s-supervisor-ttl/tasks.md)
- S005-T 在 Linux AMD64 回环 TCP 双向丢包下，8 秒租约截止后 7 毫秒完成停流。丢包期间拒绝替代 attempt，恢复后旧租约只关闭一次。PostgreSQL 集成回归 33 项通过，默认代理模式 Python 回归 405 项通过，Go 竞态测试、Ruff 和 Python 构建通过。[S005-T 验证](../specs/005t-kernel-packet-loss/tasks.md)

- S003-B 按 TDD 新增的 8 项取行用例先失败后通过。快照批次回归核对随机顺序中的行号与实际请求值。Python 本地 381 项通过，45 项需外部数据库的用例跳过。Ruff 和 Python 构建通过。

- S003-B 多文件关系的 12 项契约测试先失败后通过。快照批次回归覆盖组合引用、旧分配拒绝和随机读取的请求值映射。本地 Python 394 项通过，45 项需外部数据库的用例跳过。Ruff 和 Python 构建通过。

- S003-B 版本存储契约测试在入口缺失时失败，实现后新增 9 项通过。覆盖重启读回、跨项目拒绝、并发冲突、失败回滚、文件损坏和组合分片。本地 Python 403 项通过，45 项外部数据库用例跳过。Ruff 和 Python 构建通过。

- S005-U 在 Linux AMD64 云电脑的 rootless Docker 中实测正常停流并确认 0.173 秒。Gateway 重启后恢复 mTLS；断开 Runner 网络后在 8 秒租约截止后 11 毫秒完成停流。网络恢复前拒绝替代 attempt，恢复后只关闭一次旧租约，fencing token 递增。本地 Python 437 项通过，12 项 ClickHouse 相关测试跳过。Ruff 和 Python 构建通过。[S005-U 验证](../specs/005u-container-deployment/tasks.md)

- P04 HTTP 上传契约在路由缺失时失败，实现后新增 10 项通过，覆盖 CSV/JSONL、精确重试、版本冲突、授权拒绝、限额、错误脱敏及上传中断。本地 Python 413 项通过，46 项外部数据库用例跳过。Ruff 和 Python 构建通过。

- S005-V 在 Linux AMD64 rootless Docker 中实测，旧 attempt 的最后一条请求比 8 秒租约截止早 32.2 毫秒，进程组在截止后 5 毫秒停止。链路恢复后旧租约只关闭一次，接管 token 递增，目标未观测到重叠发流。接管容器被强杀并重启后，其旧租约仍拒绝替代 attempt。Go 竞态测试、Ruff 和 Python 构建通过。[S005-V 验证](../specs/005v-routed-container-partition/tasks.md)

- P04 控制面契约在入口缺失时失败，实现后新增 16 项通过。验证授权先于正文读取、内容与结构摘要不匹配被拒绝、损坏版本被拒绝，以及发布新版本后旧引用仍生成原行值的请求批次。本地 PostgreSQL 与容器部署回归共 464 项通过，12 项依赖 ClickHouse 的用例跳过。Uvicorn 本机 HTTP 冒烟、Ruff 和 Python 构建通过。

- P04 三项跨副本契约在 PostgreSQL 入口缺失时失败，实现后在 PostgreSQL 17.12 全部通过。两个独立 ASGI 实例覆盖精确重试、并发冲突、项目隔离、固定引用旧行读取和损坏检测。本地 Python 464 项通过，15 项 ClickHouse 或 Native 部署回归跳过。Ruff 和 Python 构建通过。

- B01 新增 5 项授权契约先失败后通过，覆盖项目和角色边界、拒绝时不读取正文，以及无效角色、重复项目键、冲突凭据和重复成员 ID 阻止启动。PostgreSQL 17.12 三项跨副本用例通过，覆盖服务账号上传、操作员权限及固定引用旧行读取。本地默认 Python 回归 434 项通过，50 项外部服务或部署用例跳过。Ruff 和 Python 构建通过。

- P04 调度契约在入口缺失时失败，实现后通过。PostgreSQL 17.12 回归覆盖并发分配无重叠、旧版本读回、同 attempt 重试和策略冲突、过期拒绝、回滚，以及旧预留摘要兼容。Python 本地 472 项通过，15 项依赖 ClickHouse 或 Native 部署的用例跳过。Ruff 和 Python 构建通过。

- P04 持久投递六项定向用例先失败后通过，覆盖 Outbox 写入失败回滚、重启重放、续租、投递前后过期、跨节点读和确认隔离、旧版本读回、旧账本迁移与 mTLS 普通通知回归。PostgreSQL 17.12 本地 Python 回归 476 项通过，15 项依赖 ClickHouse 或 Native 部署的用例跳过。Ruff 和 Python 构建通过。

- S005-W 新拓扑断言先失败后通过。在 Linux AMD64 rootless Docker 中，链路分区且 Go Runner 暂停时，监督进程在 8 秒租约截止后 12.9 毫秒完成停流。目标最后一次收到旧 attempt 请求比截止早 5.9 毫秒。恢复后单次关闭旧租约，接管流量无重叠，容器强杀后仍隔离旧租约。Python 480 项通过，12 项 ClickHouse 用例跳过。Ruff 和 Python 构建通过。[验证记录](../specs/005w-cloud-host-simulation/tasks.md)

- S005-X 在 Linux AMD64 rootless Docker 中先验证新增断言失败，再通过混合分片回归。分区期间不同分片并行，恢复后同分片按旧停流、新接管的顺序发流。云端 Python 480 项通过，12 项 ClickHouse 用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。[验证记录](../specs/005x-mixed-shard-scheduling/tasks.md)

- P04 mTLS 契约先因缺少能力声明和 Go 接收入口失败，随后验证固定版本和大整数种子、节点隔离、未确认命令重放、续租信息和迟到 ACK 拒绝。云端含独立容器拓扑的 Python 回归 481 项通过，12 项 ClickHouse 用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。[验证记录](../specs/p04-runner-command-delivery/spec.md#验证)

- P04 Go 定向契约先因准备入口缺失失败，实现后通过。真实 PostgreSQL 17.12 与 mTLS 回归覆盖固定旧版本、内容和结构摘要不匹配、非零起始行、大整数种子、ACK 前断线续读和耗尽动作。Go 竞态测试、Ruff 和 Python 构建通过。

- P04 Go 受监督工作负载定向契约先因入口缺失失败，实现后通过。PostgreSQL 17.12、mTLS Gateway 和 HTTP 目标回归核对了固定旧版本的非零起始行段、ACK 前断线后的续租与无重复请求、耗尽结果、Runner 暂停期间的硬截止停流，以及重启后相同 fencing token 的隔离。Python 本地回归 481 项通过，15 项需要 ClickHouse 或容器拓扑的用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。

- P04 调度契约先因缺少链成员入口失败，随后通过 PostgreSQL 定向验证。四项 Native 部署回归通过，覆盖在线耗尽上报、跨节点停流、断线补报、硬 TTL 和进程重启隔离后的安全回收。Go 竞态测试、Ruff 和 Python 构建通过。

- B01 成员管理契约先因缺少管理角色和身份登记入口失败。实现后 PostgreSQL 17.12 与控制面定向回归 31 项通过，覆盖项目隔离、跨副本即时撤权、重复请求、并发审计、事务回滚、分页和撤权记录持久化。Ruff 和 Python 构建通过。

- B01 执行授权最初 19 项契约因入口缺失先失败，随后通过。默认 Python 回归 457 项通过，73 项外部服务用例跳过。PostgreSQL 17.12 定向回归 34 项通过，覆盖跨副本授予和撤销后立即生效。Ruff 和 Python 构建通过。

- B01 固定计划准入前三项契约因入口缺失先失败，随后五项契约全部通过。PostgreSQL 17.12 定向回归 80 项通过，10 项依赖 ClickHouse 或 Native 部署的用例跳过。覆盖跨项目拒绝、快照及读策略变更、跨副本撤权、审计失败拒绝和无租约或命令写入。默认 Python 回归 457 项通过、78 项外部服务用例跳过。Ruff 和 Python 构建通过。

- B01 / P04 正式预留的首批 5 项契约因入口缺失先失败，随后 8 项新增契约通过。覆盖准入后撤权、审批与成员目录变化、计划损坏和冲突、预留及暂存回滚、跨节点隔离、命令重放和过期过滤。默认 Python 457 项通过、86 项跳过。PostgreSQL 17.12 集成回归 121 项通过、21 项依赖 ClickHouse 或 Native 部署的用例跳过。Ruff 和 Python 构建通过。

- B01 / P04 连接重检契约先因缺少入口失败，随后 PostgreSQL 17.12 定向 7 项通过。覆盖暂存后审批和角色撤销、跨节点与错误 token、过期、停止、计划损坏及审计写入失败。Go 竞态测试通过，回环验证包含获准请求、混合 DNS 答案、错误端口、撤权、跳转和 TLS 证书拒绝。Ruff 和 Python 构建通过。[PR 检查](https://github.com/chkch/PTS/pull/47/checks)

- B01 / P04 使用 PostgreSQL 17.12、真实 mTLS Gateway 和 Go Runner 回环目标验证正式投递。覆盖旧 Runner 隔离、节点与 fencing token 绑定、摘要不符、ACK 后拒绝、暂存后和两次连接之间撤权、未获批地址及跳转拒绝。Go 竞态回归覆盖重启后已领取命令的隔离。

- B01 / P04 固定渲染集成测试先因缺少准备入口失败。回环验证覆盖旧版本的非零起始行段、实际 POST 路径编码、查询参数、请求头和 JSON 正文、耗尽策略、计划篡改拒绝与租约取消。Go 竞态测试、Ruff 和 Python 构建通过。

- B01 / P04 生命周期契约先因执行入口缺失失败。PostgreSQL 17.12 参数集成回归 44 项通过，覆盖完成与耗尽、HTTP 故障、等待 ACK 时停流、租约截止、Gateway 断线重连，以及重启后无重复发流与超过回收缓冲后的资源释放。默认 Python 回归 463 项通过、106 项外部服务或部署用例跳过。Go 竞态测试、Ruff 和 Python 构建通过。

- B01 / P04 正式 HTTP 硬截止在 PostgreSQL 17.12、mTLS Gateway、Go Runner 和回环 Mock 上完成红绿回归。原实现暂停时，截止后 500 毫秒连接仍打开。独立监督启用后，Runner 保持暂停，Mock 在截止后 8 毫秒收到 EOF，专属进程组停止，租约保留且无 ACK。恢复后对账关闭租约，Mock 只收到首行。[正式工作负载规格](../specs/b01-p04-formal-runner-lifecycle/spec.md)

- B01 / P04 在 Linux AMD64 回环 Mock 上叠加 Runner 暂停与 mTLS Gateway 断线，使用 PostgreSQL 17.12 和 Go `FollowPreparedPlans` 验证。原回归调用方在先收到租约截止错误时未重连。修正回归入口后，Mock 在截止后 500 毫秒内收到 EOF，专属进程组停止。Gateway 离线时旧租约仍打开、无 ACK，同分片后继 attempt 被拒。新会话对账只关闭一次且无耗尽结果，Mock 只收到首行。后继 token 递增，旧连接授权和用旧 token 确认后继停流均被拒。隔离副本将监督截止推迟 2 秒后，回归按预期在 EOF 断言处失败。[正式工作负载规格](../specs/b01-p04-formal-runner-lifecycle/spec.md)

- P15 / P16 从命令行执行 26 项预检契约。实现前因入口缺失失败，实现后全部通过，覆盖各必填字段、单机模拟、主机代号相同、畸形或重复字段及错误输出脱敏。默认 Python 回归 489 项通过、108 项缺少数据库配置的集成用例跳过。Ruff 和 Python 构建通过。

- B02 控制面草稿契约先因路由缺失返回 404，随后 41 项入口用例通过。覆盖 S002 渲染、项目权限、输入上限、错误脱敏及无进程、DNS 或目标连接。默认 Python 回归 530 项通过，108 项数据库或部署用例跳过。Ruff 和 Python 构建通过。

- B02 调试契约先因路由缺失返回 404，随后 14 项入口用例通过，覆盖项目授权、目标拒绝、重定向阻断、脱敏和超时。云端本机使用独立 ASGI 服务和既有 Go Mock，导入后经调试入口发送一次 POST，返回 HTTP 200；Mock 记录收到 1 次、匹配 1 次、未匹配 0 次。默认 Python 回归 544 项通过，108 项数据库或部署用例跳过。Ruff 和 Python 构建通过。

- B02 新增 30 项草稿编辑契约在路由缺失时失败，实现后通过。验证项目隔离、普通头编辑、敏感头拒绝明文和引用往返、不合规输入脱敏，以及无进程、DNS 或目标连接。受控调试 15 项通过，仅使用服务端固定的回环 Mock 和合成数据。默认 Python 回归 575 项通过，108 项数据库或部署用例在本地跳过。Ruff 和 Python 构建通过。

- B02 断言通过和不满足用例先因入口拒绝新字段而失败。实现后受控调试 28 项通过，覆盖畸形配置、64 KiB 限制、拒绝跳转、响应值脱敏、项目授权及传输错误。独立本机 ASGI 服务与 Go Mock 验证了两个断言结果、非法配置和超限拒绝、固定目标拒绝及 Mock 停止后的 502。Mock 共收到两次，每个有效调试调用一次。默认 Python 回归 588 项通过，108 项数据库或部署用例在本地跳过。Ruff、Python 构建和 Go Mock 竞态测试通过。

- B02 草稿资产的 5 项 SQLite 入口契约先因路由缺失返回 404。实现后 SQLite 和 PostgreSQL 17.12 的 10 项契约通过，覆盖跨实例读取、角色与项目隔离、敏感头脱敏、损坏检测及并发冲突。独立回环 ASGI 进程在两种存储配置下重启后均读取同一版本，回环目标收到 0 次请求。默认 Python 回归 593 项通过、113 项依赖外部服务或部署的用例在本地跳过。Ruff 和 Python 构建通过。[草稿资产保存与固定版本读取](../specs/b02-http-draft-assets/spec.md)

- B02 固定 API 版本发布的 3 项 SQLite 入口契约先因路由缺失返回 404。实现后 SQLite 与 PostgreSQL 17.12 的草稿和发布入口回归共 14 项通过，覆盖授权、缺失与损坏、摘要不匹配、并发与跨实例精确重试、旧引用保留及无目标连接。[发布契约](../specs/b02-http-asset-publication/spec.md)

- B02 已发布引用的只读解析。新增的 6 项 SQLite 入口契约在实现前因 GET 尚未注册返回 405。实现后通过实际控制面工厂运行 SQLite 和 PostgreSQL 17.12 的草稿、发布及解析回归，25 项通过，PostgreSQL 的孤立发布记录用例因外键约束跳过。覆盖未发布、跨项目、摘要不匹配、记录损坏、跨实例及保存更新草稿后仍解析原发布引用，探针未发现解析触发 DNS 或目标连接。默认 Python 回归 601 项通过、121 项跳过，Ruff 和 Python 构建通过。[只读解析契约](../specs/b02-http-asset-publication/spec.md#已发布引用的只读解析)

- B02 新增的 6 项 SQLite 快照入口契约在路由缺失时失败。实现后通过实际控制面工厂运行 SQLite 和 PostgreSQL 17.12 的草稿、发布、解析与快照回归，36 项通过，2 项 PostgreSQL 孤立发布用例因外键约束跳过。验证旧快照在草稿更新和控制面重建后逐字节相同，篡改发布版本使快照摘要校验失败，探针未发现目标 DNS 或连接。默认回归 607 项通过、127 项跳过，Ruff 和 Python 构建通过。[快照规格](../specs/b02-http-published-snapshot/spec.md)

- 已发布 API 准入的两项入口回归先因入口不识别发布引用返回 422。实现后 8 项准入回归通过，覆盖 SQLite 与 PostgreSQL 17.12 发布存储、固定摘要绑定、同内容不同发布版本、跨项目、未发布、错误摘要、审批与环境拒绝，以及既有准入行为。探针禁止目标 DNS 或连接，数据库核验租约、Outbox 与 Runner 命令均为零。[准入规格](../specs/b01-p04-plan-admission/spec.md#已发布-http-api)

- 已发布 API 正式预留的首批十条拒绝用例先在调度入口失败。实现后，隔离 PostgreSQL 17.12 和合成数据上的相关回归通过 42 项，2 项孤立发布记录用例因 PostgreSQL 外键约束跳过。覆盖完整计划与原摘要、跨实例精确重试、旧计划兼容、发布和绑定损坏、撤销审批与角色、拒绝外部快照以及审计写入失败时的原子回滚。测试探针禁止目标 DNS 和连接，并核验预留写入正式 Outbox 事件时 Runner 命令表为空。Ruff 和 Python 构建通过。[发布快照预留规格](../specs/b01-p04-plan-reservation/spec.md#已发布-http-api-的正式预留)

- 正式命令暂存首批 13 项契约在旧实现上有 7 项失败。隔离 PostgreSQL 17.12 入口回归覆盖同内容不同发布版本、原摘要、发布标识及发起成员、撤权、审批缺失或 origin 不匹配、旧计划兼容、命令节点隔离和 Outbox 完成失败时回滚命令及审计。合成测试禁止目标 DNS 和连接。三个 PostgreSQL 相关文件共 140 项通过、26 项跳过，跳过项涉及部署、外部数据库或 PostgreSQL 外键约束。Ruff、Python 构建和差异检查通过。[已发布 API 的正式命令暂存](../specs/b01-p04-plan-reservation/spec.md#已发布-http-api-的正式命令暂存)

- 基线 `ebdf0b1` 的 PostgreSQL CI 首次在旧快照的 `paused_disconnect` 回归中报出原控制会话在 Gateway 离线时返回，第二次运行通过。该失败早于本轮修改，原回归断言保留。[首次运行](https://github.com/chkch/PTS/actions/runs/49075306780/job/150957836838) · [第二次运行](https://github.com/chkch/PTS/actions/runs/49075306780/job/150958672524)

- B02 先在旧投递行为上复现已配置测试节点的 `Connect` 超时，再使用合成数据、隔离 PostgreSQL 17.12 和同机 mTLS 接收端验证投递。覆盖能力与身份隔离、撤权和审批变更、过期与停止、篡改、原版本重放、错误 ACK 和旧正式命令逐连接授权。[投递规格](../specs/b02-published-runner-delivery/spec.md)

- B02 在旧实现运行纯渲染入口用例，18 项因发布快照被当作旧快照拒绝而失败，11 项通过。实现后 29 项全部通过。合成数据覆盖新的草稿和数据版本、同内容不同发布版本、项目与摘要不匹配、无效分片、SecretRef 拒绝及旧计划的变量与 JSON 渲染。网络探针拦截 DNS 和连接。默认 Python 回归 630 项通过、179 项本地服务或部署用例跳过。Ruff、Python 构建及差异检查通过。

- B02 的隔离 PostgreSQL 17.12 与本机 mTLS 基线回归有 12 项按预期失败，修复后相关 PostgreSQL 回归 185 项通过，26 项部署、外部数据库或外键约束用例跳过。覆盖授权决策、错误码、脱敏审计、受控投递/ACK 和旧正式命令兼容。默认 Python 回归 630 项通过、203 项跳过。Ruff、Python 构建和差异检查通过。

- 同机 mTLS 回归先在旧 Go 正式入口复现发布命令进入回调。修复后使用合成证书和快照验证测试能力、身份与注册版本绑定、成功 ACK 和重放，以及快照、计划、数据版本、origin 和租约拒绝。接收测试核验没有创建执行记录或调用逐连接授权，并进入 Linux/macOS 的 Native 竞态 CI。本地 Go 竞态测试、Ruff、Python 构建和差异检查通过。默认 Python 回归 630 项通过，203 项需要本地数据库或部署条件的用例跳过。

- B02 同机回归在接入前 5 项失败、默认入口通过，接入后 6 项通过。隔离 PostgreSQL 17.12 与本机 mTLS 上，旧发布快照命中 Go Mock 1 次，收到 HTTP 200 后完成并记录 ACK 和 `stop_run`。常规入口、错误 origin、两行、合成 SecretRef 及投递后撤销审批均为零请求。撤销用例保留拒绝审计和停流证据。[计数及审计证据](../specs/b02-published-loopback-workload/spec.md#验证)

- P02 三项 Chromium 回归在旧版页面返回 404 后失败，接入后全部通过。Go Mock 核对 URL GET 和 cURL JSON POST 的预注册请求摘要，各收到一次请求。实际 HTTP 200 分别对预期 200 通过、对预期 201 不匹配。未认证、只读、跨项目、明文敏感头及未获准目标均为零流量，浏览器仅连接控制面。默认 Python 回归 630 项通过、212 项跳过，其中 3 项 Chromium 用例单独运行。Ruff 和 Python 构建通过。[浏览器回归与复跑命令](../specs/p02-browser-http-debug/spec.md)

- B02 的两个新增 Chromium 场景在基线 `ac15203` 分别因缺少保存和读取入口失败。接入后五项浏览器回归通过。合成项目验证幂等重试、409 冲突、刷新后按原版本读取、越权及明文敏感头拒绝。草稿场景对 Go Mock 零请求，浏览器无跨源连接尝试。[浏览器草稿回归](../specs/b02-browser-http-draft-versions/spec.md#回归记录)

- B02 的两个新增 Chromium 场景在基线 `60a1d97` 因缺少发布按钮失败。接入后七项浏览器回归通过。SQLite 记录和只读解析核对旧版本的精确发布引用，重复发布仍为一条记录。摘要不符、只读成员和跨项目均无写入。修改表单或重新导入后须重新核对摘要。发布场景对 Go Mock 零请求，浏览器无跨源连接尝试。默认 Python 回归 630 项通过、216 项跳过，其中 7 项 Chromium 用例单独运行。Ruff、JS 语法和 Python 构建通过。[浏览器发布回归](../specs/b02-browser-http-publication/spec.md#回归记录)

- B02 的两个新增 Chromium 查询用例在基线 `5803413` 因入口缺失失败，接入后均通过。覆盖刷新后按原精确版本读回、未发布、摘要错误、只读及跨项目拒绝。浏览器仅发送同源 GET，合成草稿及发布记录前后相同，Mock 业务请求为零。默认 Python 回归 630 项通过、218 项跳过。Ruff、JS 语法和 Python 构建通过。[浏览器只读查询回归](../specs/b02-browser-http-publication-readback/spec.md#回归记录)

- B03 的四项 SQLite 入口测试在主干基线 `2f08a6e` 因路由缺失失败，接入后 SQLite 与隔离 PostgreSQL 17.12 各四项通过。覆盖更新版本后读回旧引用、同一引用重复出现、项目权限、未发布与摘要冲突。测试探针拦截合成目标的 DNS 和连接，校验前后记录数一致。HTTP 资产回归 44 项通过，2 项孤立记录用例因 PostgreSQL 外键约束跳过。默认回归 634 项通过、222 项跳过，Ruff 和 Python 构建通过。[验收](../specs/b03-serial-http-scenario-draft/spec.md#验收)

- B03 固定版本的三项 SQLite 入口用例在基线 `fda2594` 因缺少路由返回 404。通过实际控制面工厂和合成数据验证精确重试、并发冲突、跨项目拒绝、拒绝后无写入、旧引用与步骤顺序保留。测试探针禁止目标 DNS 和连接。独立回环 ASGI 服务分别在临时 SQLite 文件和隔离 PostgreSQL 17.12 schema 中重启，固定版本读取及精确重试的响应与原保存逐字节相同，尝试用更新的发布引用覆盖原场景版本返回 409。HTTP 资产回归 50 项通过，2 项孤立发布记录用例因 PostgreSQL 外键约束跳过。默认回归 637 项通过、225 项跳过，Ruff 与 Python 构建通过。[保存与读取规格](../specs/b03-serial-http-scenario-draft/spec.md#保存与固定版本读取)

- B03 的两项 Chromium 用例在 `d12757e` 因编辑页 404 失败，接入后两项通过。真实控制面与临时 SQLite 验证重复引用、调序、128 位精确版本、冲突后的原版本恢复、匿名及项目越权拒绝。网络探针记录零目标 DNS 查询或连接，页面未展示合成请求配置和秘密。默认回归 637 项通过、227 项跳过，Ruff、JS 语法及 Python 构建通过。[复跑命令](../specs/b03-serial-http-scenario-draft/spec.md#浏览器验收)

- B03 在基线 `9391cf9` 上，三项 SQLite 入口用例因响应与摘要缺少失败策略而失败。实现后，通过实际控制面验证默认值、显式值、非法值拒绝且无写入、新版本摘要、重建控制面后的读回，以及历史原始字节、摘要和精确重试。全程拦截合成目标 DNS 查询和连接。SQLite 与 PostgreSQL 17.12 的资产回归共 54 项通过，2 项孤立发布记录用例因 PostgreSQL 外键约束跳过。默认回归 639 项通过、229 项跳过，另有两项 Chromium 草稿回归通过。Ruff 和 Python 构建通过。[离线验收](../specs/b03-serial-http-scenario-draft/spec.md#串行步骤失败策略)

- B03 的 7 项 SQLite 快照入口用例在基线 `2b24ca5` 上因路由缺失失败。接入后通过实际控制面工厂在 SQLite 与隔离 PostgreSQL 17.12 各通过 7 项。用合成数据验证新版 API 和草稿出现后重建控制面，旧快照逐字节相同，历史草稿保留原摘要。回归覆盖场景绑定、越权、摘要错误及异常引用，拦截目标 DNS 和连接，并在拒绝后核对版本记录。HTTP 资产回归共 68 项通过、2 项孤立发布记录用例因 PostgreSQL 外键约束跳过。默认回归 646 项通过、236 项跳过，Ruff 和 Python 构建通过。[快照验收](../specs/b03-serial-http-scenario-draft/spec.md#快照验收)

- B03 两项新增 SQLite 入口用例在 `9105b44` 因有效变量映射与空映射重试返回 422 而失败。实现后 SQLite HTTP 资产回归 37 项通过，其中 18 项覆盖串行场景。Ruff 和 Python 构建通过。测试使用实际控制面、合成固定版本及隔离存储，覆盖顺序、拒绝后无写入、摘要绑定和历史版本。探针拦截目标 DNS 和连接。PostgreSQL 回归由现有 `postgres-leases` CI 作业执行。[串行步骤变量声明与引用](../specs/b03-serial-http-scenario-draft/spec.md#串行步骤变量声明与引用)

- B03 先在 `97aa000` 上运行 11 项新增 SQLite 用例，因缺少准备入口全部失败。实现后 HTTP 资产回归 48 项通过，本地缺少 PostgreSQL 测试 DSN 的 48 项交由 `postgres-leases` CI。新增用例经实际控制面保存、重建及读取固定快照，再调用离线准备入口。覆盖参数改名和 JSON 类型、非法选择器、缺失或非法正文、缺值、`stop_transaction`、完成边界和超长前缀。拦截目标 DNS 和连接。默认回归 659 项通过、249 项跳过，Ruff 和 Python 构建通过。

- B03 新增入口用例先在 `fd8ed81` 保存并读回固定快照，再因缺少离线请求准备入口失败。实现后 SQLite 入口通过，覆盖编码、模板样式字面值、无绑定兼容、未知或歧义目标和越界映射拒绝。测试拦截 DNS 与目标连接。本地默认回归 660 项通过、250 项跳过，Ruff 和 Python 构建通过。本地无 PostgreSQL 测试 DSN，双存储回归由 `postgres-leases` CI 覆盖。

- B03 的新增 SQLite 保存入口在基线 `707e743` 返回 422。实现后，实际控制面保存并重建后读回，使用合成快照校验声明、摘要、精确重试、冲突拒绝与历史无声明兼容。探针拦截目标 DNS 和连接。SQLite HTTP 资产回归 50 项通过，本地默认回归 661 项通过、251 项跳过，Ruff 和 Python 构建通过。PostgreSQL 用例由 `postgres-leases` CI 覆盖。

- B03 在 `39b09ae` 的现有准备代码上通过两步合成回归。进程内丢弃固定绑定时，次步返回 `SERIAL_QUERY_BINDINGS_INVALID`。忽略失败状态时，渲染探针使回归失败。恢复正常路径后，验证固定首步、自动交接、目标和快照保持原值、变量脱敏及四种异常前缀零渲染。SQLite HTTP 资产复跑 50 项通过、50 项 PostgreSQL 用例跳过。默认回归 661 项通过、251 项跳过，Ruff 和 Python 构建通过。

- B03 在基线 `871f032` 上先运行新增入口回归，有效的状态码声明因草稿校验返回 422 而失败。实现后，本地 SQLite 和 B02 入口回归共 80 项通过，52 项本地 PostgreSQL 用例交由 `postgres-leases` CI。探针验证不匹配时零正文解析和请求渲染，并拦截目标 DNS 与连接。回归核对状态码绑定、精确重试、末步失败及无断言的旧版本。默认 Python 回归 663 项通过、253 项跳过，Ruff、Python 构建与差异检查通过。

- B03 先在基线 `66bdb6c` 运行 SQLite 入口用例，声明因校验返回 422 而失败。实现后两项新增 SQLite 用例及 HTTP 资产回归共 54 项通过。覆盖同值不同类型、非法声明、摘要篡改、固定版本重试、历史快照、单次解析和末步判定。探针核对断言失败时零提取、零渲染，并拦截目标 DNS 与连接。默认回归 665 项通过、255 项跳过，Ruff、Python 构建与差异检查通过。54 项 PostgreSQL 本地用例因无测试 DSN 跳过，由现有 `postgres-leases` CI 作业复跑。

- P05 在 `efce19e` 的现有准备入口上通过 SQLite 定向用例。将第三步替换为撤单时，固定发布引用断言失败。跳过 JSON 正文等值检查时，查询失败后命中后续步骤准备探针。两项变更仅在各自的测试进程内生效。正常回归共 666 项通过、256 项跳过，Ruff、Python 构建与差异检查通过。测试拦截目标 DNS 和连接，本地 PostgreSQL 变体因无测试 DSN 跳过，由 `postgres-leases` CI 覆盖。

- P05 新增 SQLite 回归在 `7c42a20` 先因草稿保存返回 422 失败，实现后通过。覆盖固定版本保存与重建读回、类型和字面量、非法字段和值、绑定冲突、历史版本及脱敏。默认 Python 回归 667 项通过、257 项跳过，Ruff、Python 构建和差异检查通过。探针拦截目标 DNS 和连接。PostgreSQL 变体由现有 `postgres-leases` CI 作业复跑。

- P05 新增 SQLite 用例在 `a9fe6ae` 先因保存返回 422 失败，接入后通过。实际 ASGI 入口验证发布、固定保存、重建读回、精确重试和旧快照字节。进程内核对缺值、类型、控制字符、失败停止、冲突拒绝和脱敏。探针拦截 DNS 和目标连接。Ruff、Python 构建和差异检查通过。PostgreSQL 变体由 `postgres-leases` CI 执行。

- P05 新增 ASGI 回归在 `bb9d5e5` 因入口缺失返回 404，接入后通过。隔离 PostgreSQL 覆盖版本与摘要、跨项目、完整 origin、审批撤销、事务内角色撤销、未知状态及已获匹配审批的合成 Bearer 快照拒绝。探针拦截目标 DNS 和连接，租约、Outbox 与 Runner 命令表均为空。

- P05 在 `0b6a808` 上先用缓存首步准入的测试变体验证，次步误调度触发进程内传输断言。改为逐步重新准入后，首步 200、次步 403，历史审批无法通过当前摘要检查。固定快照读回一致，两条审计的计划摘要相同，租约、Outbox、Runner 命令、目标 DNS 和连接均为零。HTTP 资产回归 114 项通过、2 项跳过，默认回归 668 项通过、260 项跳过。Ruff、Python 构建和差异检查通过。

- P05 在 `e2a6fd9` 现有代码上通过两项新增拒绝回归和七项既有重检回归。隔离 PostgreSQL 17.12 只使用 Unix socket。用合成固定串行快照和精确项目审批验证，串行快照进入单快照记录后，暂存边界丢弃事件，已暂存命令重检拒绝缺少摘要、完整串行摘要及旧单快照摘要。原单快照和原摘要的正向对照通过。探针拦截目标 DNS 和连接。

- P05 新增持久化用例在 `44f9337` 因缺少登记入口失败，接入后与两项既有单快照拒绝回归一并通过。隔离 PostgreSQL 17.12 仅使用 Unix socket。合成固定版本验证跨实例读回、精确重试、摘要修改、相同步骤内容的错序号、错命令、错节点、旧 fencing token、审批撤销和合成 Bearer 拒绝。原单快照读回与重检通过，登记前后 Outbox 和 Runner 命令计数一致，探针拦截目标 DNS 和连接。

- S005-B 的契约测试先在旧实现上因缺少 v2 边界和门禁常量失败，实现后 30 项通过。v2 的 236 个边界与独立的有理数计算逐个相同。spool 与 ingest 回归覆盖 schema v2 批次原样上传、不合规批次不写入，以及 v1 与 v2 的存储行不合并。默认 Python 回归 685 项通过、263 项跳过，Ruff 和 Python 构建通过。[验证记录](../specs/005b-metrics-contract/tasks.md)
- S005-L 的快照入口回归先因 `SnapshotTelemetry` 不接受阈值失败，接入后通过，覆盖 k6 和 Locust 两种入口。本机真实 k6 2.4.0 和 Locust 2.48.0 对回环目标各完成 2 个请求，批次为 schema v2，`slo_counts` 为 `(0, 2)`，P100 区间宽度为 4.65% 和 4.98%。本机没有 Go，依赖 Go Mock 的完整冒烟由 CI 执行。[验证记录](../specs/005l-engine-metrics/tasks.md)
- S005-P 在 macOS arm64 的 ClickHouse 25.8.1.5101 上通过 12 项集成回归。1,200 个已知样本的 `slo_counts` 为 (600, 1140, 1188)，P50、P95、P99 的区间宽度为 4.98%、5.03% 和 5.00%。v2 边界向上取整到 1 微秒，最宽的桶为 5.71%。合并后的默认 Python 回归 690 项通过、264 项跳过，Ruff 和 Python 构建通过。[验证记录](../specs/005p-clickhouse-validation/tasks.md)
- S004-C 的 24 项回归先因缺少负载入口失败，实现后通过。Apple M4 上的真实 k6 对回环 Go Mock 执行 100 和 500 RPS 各 30 秒：稳态 RPS 为 100.00 和 500.00，偏差 0.00%，dropped 为 0，Mock 计数与引擎逐项一致。冻结阈值 1 和 5 毫秒的 `slo_counts` 与原始统计相同，P50/P95/P99 区间覆盖真值，宽度为 5.02%–5.71%，均不超过 5% 加 1 微秒。默认 Python 回归 714 项通过、264 项跳过，Ruff 和 Python 构建通过。[验证记录](../poc/S004C-validation.md)
- S006-A 的 50 项回归先因缺少 `pts_platform.engines.ws` 失败，实现后通过；Go Mock 的 7 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。Apple M4 上的真实 k6 执行 100 连接 100 msg/s 和 1000 连接 1000 msg/s 各 45 秒，稳态速率为 99.97 和 999.33 msg/s，偏差 0.03% 和 0.07%；连接、消息、应答和心跳在客户端与 Mock 之间逐项相同，每条连接 2 次 Ping 全部得到 Pong。缺失、重复和服务端断开三次故障运行中，客户端观测到的缺失 80、重复 80 和重连 20 与 Mock 相同。默认 Python 回归 764 项通过、264 项跳过，Ruff 和 Python 构建通过。[验证记录](../poc/S006A-validation.md)
- P10 的两组独立扫描在 Apple M4 上各重复 3 次，18 次运行均为 PASS：固定 200 个连接时 100、500、1000 msg/s 的稳态偏差不超过 0.19%，固定 500 msg/s 时 100、500、1000 个连接的稳态偏差不超过 0.26%；连接、消息、应答和心跳在客户端与 Mock 之间逐项相同，每条连接 1 次 Ping 全部得到 Pong。P10 的本机档据此记为通过。[验证记录](../poc/S006A-validation.md)
- S004-D 的负载回归扩展为 38 项并通过，覆盖故障配置校验、结果点采集和判定；Go HTTP Mock 的 10 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。Apple M4 上的真实 k6 对回环 Mock 执行错误状态、限流、超时、断连四次故障运行和一次 200 毫秒延迟运行，各重复 3 次，15 次运行均为 PASS，dropped 为 0：客户端的状态码分布、超时数（k6 错误码 1050）和断连数（错误码 1000）与 Mock 的计数逐项相同，按序号注入的故障数等于接收数除以间隔；延迟运行的原始耗时 P50 为 200.2–200.3 毫秒。默认 Python 回归 778 项通过、264 项跳过，Ruff 和 Python 构建通过。MAC04 的本机档据此记为通过。[验证记录](../poc/S004D-validation.md)
- WS Mock 新增乱序故障：每第 N 条应答扣到同一连接的下一条消息的应答之后再发出，连接结束时仍被扣住的计为缺失；客户端改为先记序号空洞，补上空洞的应答计为乱序，连接结束时空洞数才是缺失。Apple M4 上的真实 k6 以 20 个连接、200 msg/s、每 5 条应答扣住 1 条运行 20 秒，重复 3 次均为 PASS：客户端的乱序数 780 与 Mock 相同，缺失、重复、超时和服务端断开为 0，稳态偏差 0.6%–0.7%。改动后 P10 的 12 个配置全部重新运行并通过。默认 Python 回归 781 项通过、264 项跳过，Ruff 和 Python 构建通过；Go WS Mock 的 8 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S006A-validation.md#乱序运行)
- HTTP 和 WS 两种 Mock 新增分布延迟：`delay_ms` 为均值，`delay_dist` 为 `exponential` 时按 seed 和序号确定地抽取指数分布的延迟，上限 2000 毫秒；统计接口以每毫秒一个 bin 的直方图给出每个被回应请求实际等待的延迟。平台用客户端的原始耗时按最近秩法核对 Mock 的 P50、P90 和 P99：客户端的值不得低于 Mock，平均开销不超过 5 毫秒或均值的 5%，分位数上的开销不超过 20 毫秒或该分位数的 10%。Apple M4 上的真实 k6 以 100 RPS、均值 200 毫秒（HTTP）和 100 个连接、100 msg/s、均值 100 毫秒（WS）各运行 20 秒，各重复 3 次，6 次均为 PASS：客户端分位数与 Mock 相差不超过 1.3 毫秒，平均开销 0.7–0.9 毫秒；相同 seed 的三次运行 Mock 的分位数完全相同。改动后 P07 的 8 个配置和 P10 的 13 个配置全部重新运行并通过。默认 Python 回归 795 项通过、264 项跳过，Ruff 和 Python 构建通过；Go HTTP Mock 的 11 项和 WS Mock 的 8 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S006B-validation.md)
- WS Mock 新增服务端推送：带 `clientOrderId` 的消息是一笔订单，Mock 在决定它的应答之后推送 `events_per_order` 条事件（accepted、若干 partial_fill、filled）；`push_every_ms` 让每个已订阅连接按间隔收到 tick。订单事件和 tick 共用连接内的 `eseq`，统计接口的 `events` 给出订单数和各类事件数。客户端按 `clientOrderId` 关联事件并核对顺序，记录到第 1 条和最后 1 条事件的耗时。Apple M4 上的真实 k6 以 100 个连接、200 msg/s、每笔 3 条事件运行 20 秒，重复 3 次均为 PASS：客户端的订单数（3895–3898）和事件数（它的 3 倍）与 Mock 相同，错序和空洞为 0；以 200 个连接、100 msg/s、每 100 毫秒一条 tick 运行，重复 3 次均为 PASS：客户端收到 44800 条 tick，与 Mock 相差不超过 1 条。改动后 P10 的 15 个配置全部重新运行并通过。默认 Python 回归 802 项通过、264 项跳过，Ruff 和 Python 构建通过；Go WS Mock 的 9 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S006C-validation.md)
- WS 新增建连速率控制：`connect_rate_per_s` 让第 n 个连接在运行开始 (n−1)/速率 秒后发起，运行时长从最后一个连接建立后起算；WS Mock 用自己的时钟记录每秒接入的连接数（`connect.ramp`），判定据此核对爬坡的秒数和每秒的接入数，每秒与速率相差不超过 2 个连接或速率的 2%。Apple M4 上的真实 k6 以 1000 个连接、每秒 100 个建连，再以 1000 msg/s 运行 30 秒，重复 3 次均为 PASS：Mock 记录爬坡 10 秒，每秒接入 99–102 个，稳态偏差不超过 0.05%；以 200 个连接、每秒 20 个建连，再以 100 msg/s 运行 20 秒，重复 3 次均为 PASS：每秒接入 19–21 个，稳态偏差不超过 0.15%。改动后 P10 的 17 个配置全部重新运行并通过。默认 Python 回归 807 项通过、264 项跳过，Ruff 和 Python 构建通过；Go WS Mock 的 10 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S006D-validation.md)
- WS 新增重连上限的判定和服务端心跳：客户端在重连次数用尽后被服务端断开时放弃该连接并计入 gave_up；判定要求每次服务端断开对应一次重连或一次放弃，重连数不超过「上限 × 连接数」，放弃的连接都已用尽重连次数，出现放弃的运行不再核对稳态速率。WS Mock 新增 `server_ping_every_ms`，登录后按间隔向连接发送 Ping，统计写出的 Ping 和收到的 Pong；判定要求 Mock 的 Ping 数与客户端收到的数、与 Mock 收到的 Pong 数之差不超过接入的连接数。Apple M4 上的真实 k6 以 20 个连接、50 msg/s、每 3 条消息断开、允许重连 2 次运行 10 秒，重复 3 次均为 PASS：每条连接被断开 3 次、重连 2 次后放弃，共断开 60 次、重连 40 次、放弃 20 条；以 100 个连接、100 msg/s、每 5 秒一个服务端 Ping 运行 20 秒，重复 3 次均为 PASS：Mock 写出 400 个 Ping，客户端收到 400 个，Mock 收到 400 个 Pong。改动后 P10 的 19 个配置全部重新运行并通过。默认 Python 回归 811 项通过、264 项跳过，Ruff 和 Python 构建通过；Go WS Mock 的 11 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S006E-validation.md)
- WS 新增单条连接的重连退避：`reconnect_delay_ms` 是首次重连的延迟，之后每次翻倍，到 `reconnect_max_delay_ms` 为止，为 0 时每次都等首次延迟。客户端登录时带上由 VU 编号组成的标识，WS Mock 用自己的时钟记录每次服务端断开到同一客户端再次登录的间隔，按重连序号汇总次数和最小、最大间隔；判定要求每个序号的间隔不小于配置的延迟，且不超过延迟加 20 毫秒或 2%。Apple M4 上的真实 k6 以 20 个连接、50 msg/s、每 3 条消息断开、允许重连 3 次、首次延迟 250 毫秒运行 20 秒，重复 3 次均为 PASS：三次重连的间隔分别为 251–254、500–503 和 1000–1003 毫秒，与配置的 250、500 和 1000 毫秒相差不超过 4 毫秒。改动后 P10 的 20 个配置全部重新运行并通过。默认 Python 回归 816 项通过、264 项跳过，Ruff 和 Python 构建通过；Go WS Mock 的 12 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。对一次运行的总重连速率仍没有限制，k6 的 VU 之间没有共享状态。[验证记录](../poc/S006F-validation.md)
- HTTP Mock 新增带令牌的订单链路和业务码：`POST /v1/login` 签发令牌，`POST /v1/orders`、`GET /v1/orders/{id}` 和 `POST /v1/orders/{id}/cancel` 需要 `Authorization: Bearer` 令牌；密码错误和令牌无效返回 401，订单号未知返回 404；业务失败是 HTTP 200 加非零的 `code`，故障 `biz_error_every` 让每第 n 次下单返回业务码 1001，重复撤销返回 409001。统计接口的 `chain` 按步骤给出接收数和成功应答数，以及五种其他结局的计数。平台新增 `ChainSpec` 和链路脚本：真实 k6 以固定到达率执行链路，登录的令牌用于之后三步，下单的订单号用于查询和撤销，链路在第一个失败的步骤停止；每条链路记为一个事务，业务失败在指标契约里记为失败。判定以 Mock 的计数逐步核对，并要求每一步的请求数等于前一步的成功数、失败链路数等于各步骤失败数之和。Apple M4 上以每秒 50 条链路运行 20 秒，各重复 3 次均为 PASS：无故障运行约 1000 条链路四步全部成功；每第 4 次下单业务失败的运行中约 250 条链路在下单后停止，查询和撤销各约 750 次，与 Mock 逐步相同；稳态速率都是 50.0 链路/秒。改动后 P07 的 10 个配置全部重新运行并通过。默认 Python 回归 820 项通过、264 项跳过，Ruff 和 Python 构建通过；Go HTTP Mock 的 12 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S004E-validation.md)
- HTTP Mock 的订单链路新增 JWT 和 API Key 鉴权：`auth_mode` 为 `jwt` 时登录返回 Mock 用公开夹具密钥签发的 HS256 JWT，之后三步以 `Authorization: Bearer` 携带，Mock 校验签名和过期时间；为 `apikey` 时登录返回随机 API Key，之后三步放在 `X-API-Key` 里。一种方式的凭证不能用于另一种方式。`auth_fault_every` 让每第 n 次登录得到会被拒绝的凭证，即已过期的 JWT 或没有登记的 API Key，Mock 把它计入 `chain.auth_fault`。链路脚本按方式携带凭证；判定要求 Mock 的 `unauthorized` 等于 `auth_fault`。Apple M4 上以每秒 50 条链路、每第 4 次登录被拒绝运行 20 秒，两种方式各重复 3 次均为 PASS：约 1000 次登录中 250 次得到被拒绝的凭证，约 1000 次下单中 250 次得到 401 并使链路停止，Mock 的 `unauthorized` 和 `auth_fault` 都是 250。改动后 P07 的 12 个配置全部重新运行并通过。默认 Python 回归 821 项通过、264 项跳过，Ruff 和 Python 构建通过；Go HTTP Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S004F-validation.md)
- HTTP 链路新增 Header 继承：`ChainSpec` 的 `headers` 是每一步都发送的公共请求头，`step_headers` 按步骤覆盖一个请求头，值为 null 时这一步不发送它；名称不区分大小写，引擎自己设置的凭证和正文类型不能被覆盖或去掉。脚本对每一步依次合并公共请求头、该步骤的覆盖和引擎传入的请求头。HTTP Mock 新增 `watch_headers`，按步骤记录携带这些请求头的请求数；判定按计划核对每一步、每个请求头的数量，Mock 没有记录时为 INCONCLUSIVE，数量不符为 FAIL。Apple M4 上以每秒 50 条链路、公共请求头 `X-Tenant` 和 `X-Trace`、查询去掉 `X-Trace` 运行 20 秒，重复 3 次均为 PASS：约 1000 条链路中，Mock 在四个步骤上都记录到 `X-Tenant`，`X-Trace` 在登录、下单和撤销上记录到而在查询上为 0。改动后 P07 的 13 个配置全部重新运行并通过。默认 Python 回归 825 项通过、264 项跳过，Ruff 和 Python 构建通过；Go HTTP Mock 的 14 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S004G-validation.md)
- HTTP 链路新增漏斗的概率统计：HTTP Mock 的 `biz_error_rate_bp` 让每次下单按 seed 和尝试序号抽取的概率返回业务失败，相同的 seed 总是得到相同的失败数。平台统计每一步的转化率；配置了概率故障时，以下单的业务失败数和尝试数计算失败率的 Wilson 置信区间，置信水平为 99.9%，配置的概率必须落在区间内，否则判为 FAIL。Apple M4 上以每秒 50 条链路、25% 的下单失败概率运行 20 秒，重复 3 次均为 PASS：约 1000 次下单中 273 次业务失败，失败率 27.3%，置信区间为 22.9%–32.1%；登录、查询和撤销的转化率为 100%。改动后 P07 的 14 个配置全部重新运行并通过。默认 Python 回归 827 项通过、264 项跳过，Ruff 和 Python 构建通过；Go HTTP Mock 的 15 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S004H-validation.md)
- k6 负载新增阶梯和突发两种模式：`LoadSpec.profile` 为 `stages` 时按给定的速率逐级上升并保持，为 `spike` 时在基线速率上按固定间隔升到峰值再回落；两种模式编译为 k6 的 `ramping-arrival-rate` 执行器，运行时长由模式推出，不合规的形状在启动引擎前被拒绝。采集保留每个请求的开始时间，判定为每一级给出一个测量窗口，窗口内的请求速率与目标值的偏差不得超过 5%。Apple M4 上以 100、300、500 RPS 三级、每级保持 10 秒的阶梯和 50 RPS 基线上每 10 秒一次 500 RPS、持续 3 秒的突发各运行 3 次，均为 PASS：阶梯三级的实测速率为 99.9–100.0、300.0 和 492.2–500.0，突发的峰顶为 499.0–500.0、基线为 49.3–50.3，dropped 为 0。改动后 P07 的 16 个配置全部重新运行并通过。默认 Python 回归 831 项通过、264 项跳过，Ruff 和 Python 构建通过。[验证记录](../poc/S004I-validation.md)
- HTTP Mock 和 WS Mock 新增 TLS：以 `-tls` 启动时生成一次性根证书和 127.0.0.1 的服务证书，只接受 TLS 1.2 及以上的连接，统计接口给出完成握手的连接数和按协商版本统计的请求数。`LoadSpec`、`ChainSpec` 和 `WsSpec` 由 URL 的协议决定是否走 TLS，运行器把 Mock 宣布的根证书经 `SSL_CERT_FILE` 交给 k6，证书校验始终保持开启，判定以 Mock 的 TLS 计数为独立依据。Apple M4 上以 https 执行 100 RPS 的 echo 负载和每秒 50 条的订单链路，以 wss 执行 100 个连接 100 msg/s，各重复 3 次，均为 PASS：Mock 记录的握手数为 12、24 和 102，所有请求的协商版本都是 TLS 1.3，稳态偏差为 0、0 和不超过 0.08%；引擎没有拿到根证书时证书被拒绝。官方 macOS 版 k6 2.4.0 由 Go 1.26 构建而不读 `SSL_CERT_FILE`，TLS 配置运行在用同一提交的源码和 Go 1.27.5 构建的 k6 上，明文配置仍用官方二进制。改动后 P07 的 18 个配置和 P10 的 21 个配置全部重新运行并通过。默认 Python 回归 838 项通过、264 项跳过，Ruff、格式检查和 Python 构建通过；Go HTTP Mock 的 16 项和 WS Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 通过。[验证记录](../poc/S004J-validation.md)

## 待办

- 已解决：上传 dev 的增量及修复已同步 `main`（`9dd5dd5`），CI 六个作业通过。远端无需另建 dev，Mac 未提交改动不在上传包中。
- S03 单机 WS 密度验证正在当前 2 CPU / 8 GiB Linux 云机建立探索入口；完整验收仍需独立 Runner 与目标主机。`make engine-load-p07` 和 `make engine-ws-p10` 尚未接入 CI，需先确认共享运行器上的判定稳定，尤其是 1000 连接一档。
- Foundation 49040617555 的原 ZIP 核验因 Cloud 下载代理返回 403 阻塞，最早于 2026-12-19 23:33:08 UTC 到期。现有持久结果来自 CI 作业，整体验收沿用追踪矩阵状态。[发布证据](../poc/foundation-49040617555.md#原-zip-来源)

- FR02 的快照生成和正式预留沿用 PostgreSQL 迁移 `0014_http_api_publications`。已发布快照已通过正式命令暂存验证。同机测试节点的 mTLS 投递、接收、纯渲染、逐连接授权和固定发布快照的单请求闭环已验证。通用发布快照执行仍待接入。P02 的浏览器导入、受控断言、保存、固定版本发布和发布引用查询已自动回归。独立团队成员 ≤60 秒配置和整体验收保留 `NOT_RUN`。

- 在指定部署中配置专用 Runner CA、节点绑定与 S005-M 监督模式，补齐跨主机网络分区、主机故障和 K8s 与 VM 或物理机混合部署的停流证据。开放正式执行前完成 B01 授权。
- P04 部署时暂停旧调度器写入，迁移 PostgreSQL 后更新调度器、Gateway、命令 Worker 和 Go Runner，再启用参数调度。已有 SQLite 部署切换前须重新发布需保留的版本并核对引用。正式发流保持关闭。部署正式调度前更新租约服务和 Worker，升级到 `0012_formal_runner_receipts`，配置共享成员目录、PostgreSQL 审批、节点专用执行目录与可信 IP/端口表，同时部署支持租约停流标志的 Gateway 和 Go Runner。
- P15–P18 整栈验收标记为 `NOT_RUN`。整栈与 Scale 验收仍需 Mac M4、Linux ARM64/AMD64 和 Scale 环境。[验收追踪](V1.2-traceability.md)
- FR05 仍为 `IN_PROGRESS`，真实链路执行、独立链路、并行与漏斗待验收。P05 已具备 PostgreSQL 内部步骤身份，Runner RPC 的步骤身份传递待接入。精确端点白名单由 Runner 校验。P05 正式运行和指定环境验收均为 `NOT_RUN`。

## 下一轮入口

执行[滚动计划](delivery-readiness.md)中的 D07，先核对已有用户/项目/环境/审批和 SecretRef 契约，补齐运行配置与身份生命周期，再进入 D08 正式 HTTP 任务纵向闭环。D06 通过现有项目授权提供资产/参数 API，未提供完整压测执行、报告或 Lite Compose，不将其称为完整交付。

同机可运行的功能/故障/安装验证继续执行，不等待双主机。只有依赖指定环境的项目标记跳过/未验收；实际失败保留失败，不改为通过或环境跳过。每任务先增量，多项完成后扩大相关回归，最终提交后统一执行已有 CI。

## D07 接续检查点

本地身份模式、持久审批入口、环境/审批只读API和完整计划绑定SecretResolver完成。47个新保留用例通过；测试命令和边界见D07报告。下一轮直接推进D08，先检查scheduler/正式命令/Runner及指标消费关系，按纵向切片交付，不把只新增REST入口称为整个D08完成。按用户要求，任务完成后写入continuation摘要，直接进入下一任务；不等待“继续”。

## D08 J01 检查点

D07已同步main c6976e5；J01公开正式任务预留/查询完成，17新例通过，尚不是整个D08。下一切片J02生产Runner发布能力，保留旧模式拒绝、端点复检和硬TTL，再J03指标/结果与J04端到端。continuation.md保存了接续摘要，用户要求无需逐轮询问继续。

## D08 J02 检查点

J01 main=4049858。J02新增pts-runner、生产发布节点显式配置与独立执行方法，5个真实部署例有通过证据；保留旧模式拒绝。CLI清理时的schema锁冲突已通过fixture自有session drain修复并增量重试。下一项J03真实请求指标、持久补传与结果可信度；再J04完整同机闭环。尚不能将D08或后续任务标为完成。

## D08 J03 M01 检查点

J02 main=98cad03。M01真实请求观察及SQLite持久密封完成；尚未自动上传，也未完成结果判定。下一切片M02复用mTLS上传与补传，M03结合PG停流/固定行数/CH去重与完整性判定，再M04接Secret。仅在所有这些与J04同机闭环通过后标完整D08。

## D08 J03 M02 检查点

M01已同步main 15a1868；M02生产上传进程及重启补传验证完成，真实CLI/PG/mTLS/CH单例通过，预密封批次仅用于上传生命周期，不能称作完整发流E2E。下一项M03公开结果与可信度，之后M04 Secret及J04实际CLI整链测试。

## D08 J03 M03 检查点

M02已同步main f57e1c1。M03当前执行结果完成，29新例和149项相关批次通过，另有元数据表锁超时/恢复新例。当前交付分支delivery/d08-completion用于合并后续M04/J04，完整D08验证后一次同步main，减少每小片重复全套CI。下一项正式Secret接入，原有Native禁止不能简单删除，需绑定原命令/节点/租约和当前授权。

## D08 J03 M04 检查点

M03交付分支730add0；M04带Secret固定发布任务切片已通过。新增RPC只由证书节点取得原有效命令的精确固定引用，逐请求取值，Runner不增加控制面PG权限；默认能力/节点/placement关闭。26个新Python例、Go2顶层/6子例及直接旧消费方通过，见M04证据。保存接续摘要后直接J04实际进程整链：公开上传/发布、审批CLI、Worker、Gateway、Runner、遥测、CH和结果；再合并main。
