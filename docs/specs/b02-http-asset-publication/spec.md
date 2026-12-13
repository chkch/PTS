# B02 固定 HTTP API 版本发布

`PUT /api/v1/projects/{project_id}/apis/{request_id}/versions/{version}/publication` 接收最多 1 KiB 的严格 JSON 对象 `{"content_sha256":"<64 位小写十六进制摘要>"}`。路径和项目编辑授权沿用草稿资产入口。未认证返回 401，缺少权限返回 403，均先于正文读取或资产查询。

服务端按项目、请求标识及固定版本读取并重新验证已保存草稿。缺失返回 404，合法摘要与草稿不匹配返回 409，非法请求返回固定 422 错误码，存储不可用或草稿损坏沿用草稿错误。成功返回 200、`Cache-Control: no-store` 和 `{project_id, request_id, version, content_sha256, status: "published"}`。

发布记录按同一项目、请求标识及版本原子写入且不可覆盖。精确重试和并发同值发布返回相同引用。不同摘要不会创建或替换发布，加存另一个草稿版本不会改变原引用。SQLite 与 PostgreSQL 复用现有不可变版本写入机制；PostgreSQL 使用迁移 `0014_http_api_publications`。

发布记录只保存引用所需数据。草稿内容仍保存在原位置，敏感头保留固定版本的 `SecretRef`。发布只验证和持久化，无密钥解析、目标访问或请求执行。

## 已发布引用的只读解析

`GET /api/v1/projects/{project_id}/apis/{request_id}/versions/{version}/publication?content_sha256=<摘要>` 沿用发布入口的项目与角色授权、路径校验及成功响应。客户端必须提供恰好一个 64 位小写十六进制摘要，缺失、重复或畸形时返回 422 `HTTP_REQUEST_DRAFT_PUBLICATION_INVALID`。401 和 403 先于摘要校验和资产查询。

按项目、请求标识及固定版本读取发布记录，并用草稿读取契约重新验证对应的已保存草稿。发布记录缺失时返回 404 `HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND`。草稿缺失或损坏、发布记录包含额外内容或与草稿摘要不一致时返回 500 `HTTP_REQUEST_DRAFT_VERSION_CORRUPT`。存储不可用返回 503。两条记录一致且与调用方摘要不匹配时返回 409 `HTTP_REQUEST_DRAFT_REF_MISMATCH`。

成功返回相同的 `published` 引用及 `Cache-Control: no-store`。解析只读取固定版本，保留存储的 `SecretRef`，无明文密钥读取、目标连接、请求执行或写入。保存较新草稿后，旧发布引用仍按原版本和摘要解析。

## 验收

通过实际控制面工厂，在 SQLite 和 PostgreSQL 验证跨实例精确重试、并发、项目和角色隔离、草稿缺失或损坏、非法或错误摘要，以及较新草稿保存后旧发布引用保持稳定。

只读解析回归通过同一控制面工厂覆盖已保存未发布、跨项目、摘要不匹配、发布记录与草稿损坏，以及控制面重建后旧引用的稳定性。
