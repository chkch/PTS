# P04 控制面参数文件与执行配置

控制面在 `/api/v1` 下挂载现有参数文件上传路由。运维配置预置服务账号，将每个高熵 Bearer 凭据的 SHA-256 摘要绑定到允许写入的项目列表。服务账号可以在这些项目内上传文件和生成参数执行配置，项目成员则按 B01 角色授权。无有效凭据返回 401，凭据有效但缺少项目授权返回 403，两者均先于正文读取。

`POST /api/v1/projects/{project_id}/dataset-execution-config` 接收 JSON，包含完整 `dataset_ref` 和可选 `read_policy`。服务核对路径项目、文件版本、内容和结构摘要以及持久化内容，返回可序列化的参数执行配置。配置保存完整引用和读取策略。请求正文上限 8 KiB，配置错误返回稳定错误码。版本不存在返回 404，摘要不匹配返回 409，存储损坏返回 500。响应不包含参数原值。

内部分片消费使用配置和可信分配区间重新打开 Reader。复用不可变版本读取与 RowReader 检查，确保旧配置在新版本发布后仍只取旧版本的行，且不能使用另一版本或项目的分配。配置端点生成配置供执行准备使用，正式调度与部署验收在后续完成。

## 启动与调用

- 在私有目录配置 `PTS_DATASET_DB` 为持久化 SQLite 文件路径。将 `PTS_PROJECT_WRITERS_FILE` 指向运维维护的 JSON 文件，其格式为 `[{"token_sha256":"<64 位小写十六进制摘要>","projects":["project-a"]}]`。使用 `secrets.token_urlsafe(32)` 生成凭据，使用该字符串的 ASCII 字节计算 SHA-256，并通过凭据管理渠道分发原始 Bearer 值。授权文件在进程启动时加载，轮换凭据或修改项目授权后重启控制面。
- 本机可运行 `uv run --locked --with 'uvicorn<1' uvicorn pts_platform.control_plane:app_from_environment --factory`。部署入口使用 TLS，SQLite 由单个控制面部署持有。
- 调用 `PUT /api/v1/projects/{project_id}/datasets/{dataset_id}/versions/{version}` 上传参数文件，将响应的 `ref` 原样作为配置请求的 `dataset_ref`。两个请求均携带 `Authorization: Bearer <token>`。配置可使用默认顺序读取，或通过 `read_policy` 指定随机顺序与种子。
- 执行准备侧解析 `DatasetExecutionConfig` 后，传入可信项目 ID 与分配区间打开 Reader。配置端点只解析和验证固定引用，分片预留及执行授权仍由调度流程负责。

跨副本部署可使用 [PostgreSQL 共享版本存储](../003b-dataset-replica-storage/spec.md)。

项目成员可以通过 [B01 项目角色配置](../b01-p04-project-rbac/spec.md) 获得上传或生成执行配置的权限。
