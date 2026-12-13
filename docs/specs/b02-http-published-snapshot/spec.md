# B02 已发布 HTTP API 的 S002 快照

`GET /api/v1/projects/{project_id}/apis/{request_id}/versions/{version}/publication/snapshot?content_sha256=<摘要>` 沿用[已发布引用解析](../b02-http-asset-publication/spec.md#已发布引用的只读解析)的项目编辑授权、路径、固定摘要和错误契约。未发布返回 404，摘要不匹配返回 409，发布记录或草稿损坏返回 500，存储不可用返回 503。401 和 403 先于摘要校验和记录查询。

返回 200、`Cache-Control: no-store` 和 [S002 快照](../002-http-resolution/spec.md)。服务端将发布解析时校验过的同一份草稿作为 API 层交给 S002 解析器。快照的 `payload.publication` 包含项目、请求标识、版本、内容摘要及已发布状态，S002 摘要覆盖该引用和解析后的请求。没有发布引用的既有 S002 快照沿用原序列化及摘要。

该入口只读。S002 的敏感头规则继续要求 `SecretRef`，返回的快照保留引用和固定密钥版本。快照生成不查找真实密钥、不生成运行时请求、不解析目标 DNS 或建连。正式执行、调度与 UI 留在本轮范围之外。

## 验收

通过控制面工厂分别验证 SQLite 与 PostgreSQL。检查项目与角色隔离、缺失或非法摘要、未发布、摘要冲突、发布和草稿损坏。保存更新版本并重建控制面后，旧引用仍返回相同快照和摘要。更改快照内的发布引用会使摘要校验失败。测试探针禁止目标 DNS 和连接。
