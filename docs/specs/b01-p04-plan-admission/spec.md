# B01 P04 固定计划准入

## 契约

`POST /api/v1/projects/{project_id}/dataset-execution-admission` 检查 P04 固定参数计划。正文包含 `environment` 和 `plan`。目前计划版本 1 包含单个 S002 HTTP `snapshot` 和一个 P04 固定参数 `dataset`，沿用 `DatasetExecutionConfig`。快照校验自身摘要。服务端用现有 canonical JSON 对完整计划计算 SHA-256，并依据快照的 HTTP base URL 推导唯一目标 origin。路径不参与 origin 比较，HTTP(S) 默认端口省略，DNS 名称按小写比较。HTTP 快照、固定参数版本、读取策略或计划版本的变化会改变审批摘要。环境与完整 origin 集合继续按 B01 精确匹配，PRO 禁用。

调用者须为该项目的 operator 或 admin。角色初检在读取正文之前进行。HTTP 快照与参数引用均须属于路径中的项目，参数读取须使用 P04 唯一行段策略。JSON 禁止重复键、额外字段、压缩及超过 64 KiB 的正文。运维可用 `DatasetExecutionPlan.authorization` 从相同计划值生成审批字段。请求正文不接收独立摘要、origin 集合或调度决策。单个快照是本版本计划的全部初始 HTTP 目标，新增目标形态需要演进计划版本。

服务端在 PostgreSQL 同一事务中使用项目成员变更锁重检有效角色并写准入审计。可解析、同项目的计划记录授权成功、审批拒绝或事务内撤权拒绝。审计只记项目、主体、环境、计划摘要、判定与数据库时间。没有完成审计的请求返回失败。成功返回空 204，表示此时通过授权检查，不签发可复用凭证。项目管理员可从 `GET /api/v1/projects/{project_id}/execution-audit-logs?after=0` 按事件 ID 分页读取。

## 派发边界

准入需要配置 `PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN` 并应用数据库迁移。现有内部参数分片准备保留部署回归和兼容调用。正式准入不分配资源或产生 Runner 命令。后续将同一固定计划带入正式预留和派发事务，在两个写入点重检授权，并将 Runner 输入绑定到同一计划。连接时的 DNS、IP/端口与逐跳重定向重检完成后再开放正式执行。
