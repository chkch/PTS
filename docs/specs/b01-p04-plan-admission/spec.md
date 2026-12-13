# B01 P04 固定计划准入

## 契约

`POST /api/v1/projects/{project_id}/dataset-execution-admission` 检查 P04 固定参数计划。正文包含 `environment` 和 `plan`。目前计划版本 1 包含单个 S002 HTTP `snapshot` 和一个 P04 固定参数 `dataset`，沿用 `DatasetExecutionConfig`。快照校验自身摘要。服务端用现有 canonical JSON 对完整计划计算 SHA-256，并依据快照的 HTTP base URL 推导唯一目标 origin。路径不参与 origin 比较，HTTP(S) 默认端口省略，DNS 名称按小写比较。HTTP 快照、固定参数版本、读取策略或计划版本的变化会改变审批摘要。环境与完整 origin 集合继续按 B01 精确匹配，PRO 禁用。

调用者须为该项目的 operator 或 admin。角色初检在读取正文之前进行。HTTP 快照与参数引用均须属于路径中的项目，参数读取须使用 P04 唯一行段策略。JSON 禁止重复键、额外字段、压缩及超过 64 KiB 的正文。运维可用 `DatasetExecutionPlan.authorization` 从相同计划值生成审批字段。请求正文不接收独立摘要、origin 集合或调度决策。单个快照是本版本计划的全部初始 HTTP 目标，新增目标形态需要演进计划版本。

## 已发布 HTTP API

计划版本 1 也可提交 `plan.publication` 与原有 `plan.dataset`。`publication` 使用[固定发布引用](../b02-http-asset-publication/spec.md)，包含 `project_id`、`request_id`、正整数 `version`（最多 128 位十进制数字）、`content_sha256` 和 `published` 状态（默认）。含发布引用的计划由服务端填充快照；同时提供 `publication` 与 `snapshot` 或直接提交含发布元数据的 `snapshot` 返回 422。既有 `plan.snapshot` 格式及其审批摘要保持兼容。

服务端先校验角色及发布引用和参数引用的项目，再用路径项目和完整固定引用调用 `HttpDraftVersionStore.snapshot_published`。跨项目返回 403，未发布返回 404，发布内容摘要不符返回 409，记录损坏返回 500，存储未配置或不可用返回 503。以上拒绝未形成准入计划，不写计划决策审计。

运维用服务端生成的完整 S002 快照（含 `payload.publication`）和固定数据集组成版本 1 的规范计划。审批摘要按现有 B01 规范 JSON 覆盖 `schema_version`、`snapshot` 和 `dataset`，审批 origin 从该快照推导。控制面沿用 `PTS_EXECUTION_APPROVALS_FILE` 提供的审批，继续检查环境、角色、精确 origin 和计划摘要。可解析但无匹配审批的计划返回 403，并记录该计划的实际摘要。准入仅返回空 204 并记录决策。快照保留 `SecretRef`，整个过程无目标 DNS、连接、租约或调度投递。

服务端在 PostgreSQL 同一事务中使用项目成员变更锁重检有效角色并写准入审计。可解析、同项目的计划记录授权成功、审批拒绝或事务内撤权拒绝。审计只记项目、主体、环境、计划摘要、判定与数据库时间。没有完成审计的请求返回失败。成功返回空 204，表示此时通过授权检查，不签发可复用凭证。项目管理员可从 `GET /api/v1/projects/{project_id}/execution-audit-logs?after=0` 按事件 ID 分页读取。

## 派发边界

准入需要配置 `PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN` 并应用数据库迁移。现有内部参数分片准备保留部署回归和兼容调用。正式准入不分配资源或产生 Runner 命令。后续将同一固定计划带入正式预留和派发事务，在两个写入点重检授权，并将 Runner 输入绑定到同一计划。连接时的 DNS、IP/端口与逐跳重定向重检完成后再开放正式执行。
