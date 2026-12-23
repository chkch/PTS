# 单进程控制面运行说明

范围为 D06：现有授权 API、PG 持久存储、配置与健康、显式迁移。需要已有 PostgreSQL 17 与 ClickHouse 25.8 服务。当前未提供 Compose 一键安装、公开登录、通用 Runner 服务或创建压测到报告的完整产品流程。

## 安装和配置

开发环境使用 Python 3.12 和 `make bootstrap`；独立部署安装本批构建的 wheel，使用包内迁移文件，不依赖仓库工作目录。

运维通过进程环境或密钥管理配置：

| 变量 | 说明 |
|---|---|
| PTS_POSTGRES_DSN | 必填，显式数据库名；支持 libpq URI/keyword 格式，凭据不提交 Git |
| PTS_CLICKHOUSE_DSN | 必填，`http(s)://user:password@host:port/database`；拒绝 query/fragment；HTTPS 保持证书验证 |
| PTS_PROJECT_MEMBERS_FILE 或 PTS_PROJECT_WRITERS_FILE | 至少一份，使用既有成员/服务账号 JSON 契约，文件由运维管理；加载错误阻止启动 |
| PTS_BIND_HOST | 默认 `127.0.0.1`，可使用数字地址或 localhost；远程访问按部署边界设置并配 TLS/反向代理 |
| PTS_BIND_PORT | 默认 3000，有效范围 1024–65535 |
| PTS_DEPENDENCY_TIMEOUT_SECONDS | 默认 3，范围 1–10；设置探测连接/查询超时及控制面 PG 连接超时，不等于整个 HTTP 请求总时限 |

成员文件格式示意，替换尖括号后使用：

```json
[{"member_id":"admin","token_sha256":"<64 位小写 SHA-256>","project_roles":{"demo":"admin"}}]
```

通过标准库 `secrets.token_urlsafe(32)` 生成 43 字符 Bearer 凭据，计算其 ASCII 字节的 SHA-256，仅将摘要放入文件，原凭据通过凭据管理渠道分发。服务账号文件格式沿用[原控制面说明](../specs/003b-dataset-execution-config/spec.md)。文件权限限定到运行用户；配置在启动时读取，修改授权或轮换后重启所有实例。

新运行入口统一使用 PTS_POSTGRES_DSN。若提供旧的 PTS_DATASET_POSTGRES_DSN 或 PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN，必须与其完全相同；拒绝同时配置 PTS_DATASET_DB。原 SQLite 工厂仍用于既有本地测试，此限制只针对新的正式运行入口。

正式 runtime 使用 PostgreSQL 审批，运维执行 `pts-platform approvals <project> <inventory.json>` 配置；不要同时设置旧 `PTS_EXECUTION_APPROVALS_FILE`。`PTS_HTTP_DEBUG_FIXTURES_FILE` 继续沿用，默认无批准、无调试目标。身份及可选 `PTS_SECRETS_FILE` 见 [D07 契约](../specs/runtime-access/spec.md)。不要将环境文件、明文 DSN、凭据或原始响应提交 Git。

## 迁移、检查和启动

```bash
pts-platform migrate
pts-platform check
pts-platform serve
```

从源码运行可分别使用 `make db-migrate`、`make health`、`make dev`。旧 `uv run --locked alembic -c alembic.ini upgrade head` 仍可用，但仅迁移 PG；规范文件现位于 `apps/platform/src/pts_platform/migrations`，打包后位于 `pts_platform/migrations`。

migrate 依次执行 PG head、CH 现有指标表初始化，再验证实际结构。必须由持有相应建表/迁移权限的运维账号显式执行；服务启动与健康接口均不执行 DDL。PG/CH 没有跨库原子事务，CH 阶段失败时 PG 可能已经完成，命令仍非零退出。修复依赖后可幂等重试；不要据此假设整体回滚。不要并发运行迁移，多实例迁移编排、备份和恢复见后续 D17。

check 同时校验应用配置与真实依赖，输出仅有固定状态和组件类别，成功退出 0，依赖/结构不就绪退出 1，配置无效退出 2。serve 在检查成功后才完成 ASGI 启动；SIGTERM 使用 Uvicorn 的正常关闭流程。运行不会自动调度或发流。

## 健康与故障处理

- `/health/live` 只表示进程存活，正常返回 200。
- `/health/ready` 要求 PG 当前迁移 heads 与包内 heads 完全匹配、核心资产/角色表可查询、CH 指标列类型与 MergeTree 引擎符合契约；正常返回 200，否则返回 503，并区分 schema_mismatch / unavailable。
- 数据库暂时断开或表结构改变时，存活仍为 200，就绪为 503；修复依赖/结构后就绪可自动恢复。启动检查失败则进程退出，需修复后重启。
- 健康检查不读取用户数据内容，不返回 DSN、密码、SQL 错误正文或文件正文。生产部署需在外层限制访问/并发并设置请求总时限；探测有各阶段超时，驱动内部仍可能进行有限重试。

用户/项目 API 继续要求原有 Bearer 凭据和项目角色。已有草稿、版本、参数与成员管理接口见 `/docs`；这些接口不代表正式压测执行和报告已交付。Mac、双架构、独立主机和 Scale 的验收保持单列，不能用当前同机结果代替。
