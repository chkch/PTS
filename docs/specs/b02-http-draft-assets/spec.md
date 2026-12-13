# B02 项目内 HTTP 草稿资产

沿用现有 API 草稿的 `{spec, config}` 和项目编辑授权。两个入口均允许本项目的编辑者、管理员和受信项目写入服务账号。未认证返回 401，缺少项目编辑权限返回 403，且在读取正文或查询资产前拒绝。

- `PUT /api/v1/projects/{project_id}/apis/{request_id}/versions/{version}` 保存草稿。客户端提交导入或编辑入口返回的完整草稿。正文沿用 64 KiB JSON 上限及严格 JSON 校验。草稿内的项目和请求标识必须与路径匹配，每个标识占一个路径段。版本为 1–128 位十进制正整数，无前导零。
- `GET /api/v1/projects/{project_id}/apis/{request_id}/versions/{version}` 读取该标识所指的已保存版本。成功返回 200 和 `{version, status, content_sha256, draft}`，其中 `status` 为 `draft`。两条路由成功时均返回 `Cache-Control: no-store`。
- 项目、请求标识和版本组成唯一键。首次保存原子写入。以同键重试相同规范化草稿返回同一结果，同键异内容返回 409；并发时保留首个已提交版本。需要保存修改时使用另一个版本，旧版本仍可按原标识读取。缺失版本返回 404，非法标识或草稿返回固定 422 错误码。不可用或损坏的存储返回固定错误码。
- 数据层复用参数资产的 SQLite/PostgreSQL 不可变写入及查找机制，使用独立草稿版本表。草稿沿用 S002 规范化、SHA-256 和编辑校验。读取重新核验项目、请求标识、内容摘要和草稿约束。
- 敏感头必须删除或绑定固定版本的 `SecretRef`。保存和读取只处理引用及编辑后的草稿，不解析密钥、访问目标、渲染发送或启动执行。

生产控制面沿用 `PTS_DATASET_DB` 或 `PTS_DATASET_POSTGRES_DSN` 所选的存储。SQLite 启动时创建草稿版本表；PostgreSQL 控制面须先应用 Alembic 迁移。现有参数资产及其版本保持可用。

## 验收

用合成草稿通过真实控制面工厂保存，从新实例读取。在 SQLite 和迁移后的 PostgreSQL 验证项目角色和跨项目隔离、请求标识校验、无效 JSON 和草稿拒绝、敏感头明文拒绝、SecretRef 往返、幂等重试、同键并发冲突和旧版本保留。浏览器保存和读取见[固定草稿版本规格](../b02-browser-http-draft-versions/spec.md)。P02 团队 60 秒配置与整体验收，以及 P15–P18 仍需独立验收。
