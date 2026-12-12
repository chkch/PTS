# P04 跨副本参数文件版本存储

- 多个控制面实例可使用同一 PostgreSQL 数据库及 schema。运维先运行 Alembic 迁移，再以 `PTS_DATASET_POSTGRES_DSN` 启动各实例。单实例可继续用 `PTS_DATASET_DB` 选择 SQLite。启动时须且只能配置一个存储。
- 以项目、数据集 ID 和版本为唯一键。一次事务写入元数据和完整文件。两个实例并发发布时，完全相同的元数据和字节可重试成功，内容或结构不同则返回 409，且原版本保持可读。
- 复用现有项目授权、上传限制、固定引用与文件校验。另一实例可读取已提交版本，发布新版本后旧引用仍解析到原行值。存储损坏沿用已有错误码。
- 使用独立的 `parameter_dataset_versions` 表，以文本保存版本号和元数据，以 BYTEA 保存文件。调度租约账本继续使用自身的版本登记。现有 SQLite 文件可由原后端继续读取。切换存储前须按原项目、版本、结构和字节重新发布需要保留的 SQLite 版本，并核对完整引用。
- 验收使用真实 PostgreSQL 与两个独立构造的 ASGI 应用，覆盖跨副本读取、精确重试、并发冲突、项目隔离和损坏检测。

## 部署

1. 将 `PTS_POSTGRES_DSN` 指向目标数据库及 schema，用迁移账号执行 `uv run --locked alembic upgrade head`。如共用租约账本数据库，迁移沿用该账本的现有 Alembic 历史。
2. 各控制面副本使用相同的 `PTS_DATASET_POSTGRES_DSN` 目标和一致的 [B01 项目成员或服务账号配置](../b01-p04-project-rbac/spec.md)，清除 `PTS_DATASET_DB`。控制面数据库账号需要目标 schema 的 USAGE，以及 `parameter_dataset_versions` 表的 SELECT 和 INSERT 权限。
3. 沿用[控制面启动与调用方式](../003b-dataset-execution-config/spec.md#启动与调用)。先通过一个副本上传文件，再用另一个副本生成固定版本执行配置。
