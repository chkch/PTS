# V1.2 循环检查点

## 已交付事项

- S001–S004-B 已合并至 `main`。包含本地资源预检、HTTP 配置解析与安全运行时、数据集解析与唯一分片计划，以及 k6/Locust 冒烟测试和单 API 快照执行。
- S005-A/B 已合并至 `main`。包含 Go Native Executor 的本地 TTL 与停流原型，以及固定延迟桶、批次键和保守水位契约。
- S005-C 已合并至 `main`。PostgreSQL 原子预留宿主与节点额度、唯一数据行段和账户租约，并持久化 fencing、账户隔离状态与 Outbox 事件。[PR #7](https://github.com/chkch/PTS/pull/7)
- S005-D 已合并至 `main`。Telemetry Ingest 接收 JSON/gzip 批次，ClickHouse 同步写入成功后返回 ACK，查询按逻辑批次键去重并检测同键异内容。[PR #8](https://github.com/chkch/PTS/pull/8)
- S005-E 交付 Runner 指标上传与 SQLite 持久化队列。按批次数与正文大小限制积压，校验 ACK 后逐批清理，重启时保留原键补传。[S005-E 规格](../specs/005e-runner-spool/spec.md) · [PR #9](https://github.com/chkch/PTS/pull/9)

## 验证结果

- 双数据库本地回归通过 379 项 Python 测试，其中 PostgreSQL 17.12 集成用例 16 项、ClickHouse 25.8.1.5101 集成用例 8 项。Ruff 和 Python 构建通过。[S005-C 验证](../poc/S005C-validation.md) · [S005-D 验证](../poc/S005D-validation.md)
- 合并前 GitHub CI 全部通过，PR #7 为 5 项，PR #8 为 6 项，覆盖 Linux/macOS Python、引擎冒烟回归以及相应数据库集成。[PR #7 检查](https://github.com/chkch/PTS/pull/7/checks) · [PR #8 检查](https://github.com/chkch/PTS/pull/8/checks)
- S005-E 本地通过 367 项无需外部数据库的 Python 测试、9 项 ClickHouse 25.8.1.5101 集成测试，以及 Ruff 和 Python 构建。ClickHouse 验证覆盖写入后丢 ACK、重启补传和报表去重。

## 待办

- Runner 注册与停流对账、Outbox 投递、引擎指标 SDK 接入、遥测网络认证、定时上传和退避。开放正式执行前完成 B01 授权。
- S003-B 数据集随机取行、join 和多文件支持。
- P15/P17/P18 整栈验收标记为 `NOT_RUN`。整栈与 Scale 验收仍需 Mac M4、Linux ARM64/AMD64 和 Scale 环境。[验收追踪](V1.2-traceability.md)

## 下一轮入口

从最新 `main` 新建分支，实现 Runner 注册与停流对账。复用 S005-A 本地 TTL 和 S005-C PostgreSQL 租约与 fencing，先覆盖旧 token 拒绝、停流确认幂等和重启后租约对账。[本地停流规格](../specs/005a-native-executor/spec.md) · [租约规格](../specs/005c-postgres-leases/spec.md)
