# V1.2 循环检查点

## 已交付事项

- S001–S004-B 已合并至 `main`。包含本地资源预检、HTTP 配置解析与安全运行时、数据集解析与唯一分片计划，以及 k6/Locust 冒烟测试和单 API 快照执行。
- S005-A/B 已合并至 `main`。包含 Go Native Executor 的本地 TTL 与停流原型，以及固定延迟桶、批次键和保守水位契约。
- S005-C 已合并至 `main`。PostgreSQL 原子预留宿主与节点额度、唯一数据行段和账户租约，并持久化 fencing、账户隔离状态与 Outbox 事件。[PR #7](https://github.com/chkch/PTS/pull/7)
- S005-D 已合并至 `main`。Telemetry Ingest 接收 JSON/gzip 批次，ClickHouse 同步写入成功后返回 ACK，查询按逻辑批次键去重并检测同键异内容。[PR #8](https://github.com/chkch/PTS/pull/8)

## 验证结果

- 双数据库本地回归通过 379 项 Python 测试，其中 PostgreSQL 17.12 集成用例 16 项、ClickHouse 25.8.1.5101 集成用例 8 项。Ruff 和 Python 构建通过。[S005-C 验证](../poc/S005C-validation.md) · [S005-D 验证](../poc/S005D-validation.md)
- 合并前 GitHub CI 全部通过，PR #7 为 5 项，PR #8 为 6 项，覆盖 Linux/macOS Python、引擎冒烟回归以及相应数据库集成。[PR #7 检查](https://github.com/chkch/PTS/pull/7/checks) · [PR #8 检查](https://github.com/chkch/PTS/pull/8/checks)

## 待办

- Runner 指标上传与持久化 spool、Runner 注册与停流对账、Outbox 投递、引擎指标 SDK 接入。开放正式执行前完成 B01 授权。
- S003-B 数据集随机取行、join 和多文件支持。
- P15/P17/P18 整栈验收标记为 `NOT_RUN`。整栈与 Scale 验收仍需 Mac M4、Linux ARM64/AMD64 和 Scale 环境。[验收追踪](V1.2-traceability.md)

## 下一轮入口

从最新 `main` 新建分支，复用 S005-B 批次键和 S005-D ACK 契约，接入 Runner 指标上传与有界持久化 spool。首轮测试覆盖上传失败保留批次、按 ACK 清理对应批次、重启后用原键补传。[S005-D 接收契约](../specs/005d-telemetry-ingest/spec.md)
