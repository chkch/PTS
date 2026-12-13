# B03 串行 HTTP 场景草稿校验

`POST /api/v1/projects/{project_id}/http-scenario-drafts/validate` 接收 `mode: serial` 与 `steps` 数组。数组须含 1–100 步，JSON 正文上限 64 KiB。每步使用现有 HTTP 发布引用结构，带项目、请求标识、最多 128 位的正整数固定版本和 SHA-256 内容摘要。可以重复引用同一固定版本。数组顺序即串行顺序。

沿用项目编辑授权，先于读取正文和查询发布记录。正文结构非法或任一步跨项目返回 422，错误码 `HTTP_SCENARIO_DRAFT_INVALID`，仅含固定错误码。所有步骤通过结构和项目检查后，按原顺序用现有只读发布解析器核验。未发布返回 404，摘要不符返回 409，损坏或存储不可用沿用解析器的 500 或 503。只返回完整成功结果或首个失败。

返回 200 和 `Cache-Control: no-store`。结果包含 `mode` 与原顺序的已核验发布引用；发布更新版本后，旧引用仍解析到旧版本。校验只读取固定版本和发布记录，范围限于串行草稿的顺序和引用。

## 验收

在 SQLite 临时文件及隔离 PostgreSQL schema 中，通过实际控制面 ASGI 路由验证，并使用控制面 API 创建合成发布记录。校验不同请求、更新版本、重复引用及提交顺序，检查认证、编辑权限、跨项目、未发布、摘要冲突及非法草稿。测试拦截目标 DNS 和连接，检查发布记录数量与提交前一致。

## 保存与固定版本读取

`PUT /api/v1/projects/{project_id}/http-scenario-drafts/{scenario_id}/versions/{version}` 接收与校验入口相同的正文。项目编辑授权先于正文读取。场景标识沿用资产标识约束，版本使用 1–128 位十进制正整数，不允许前导零。保存先复用串行步骤校验，全部通过才按项目、场景标识与版本原子写入。保存正文包含有序的完整发布引用，同一引用可重复出现。内容摘要为规范化 JSON 的 SHA-256，数组顺序参与摘要计算。

`GET` 在同一路径读取该项目和场景的指定版本，校验存储摘要及草稿结构。读取使用保存的引用，无需查询最新 API 或重新解析发布记录。保存和读取成功均返回 200、`Cache-Control: no-store` 及 `project_id`、`scenario_id`、`version`、`status: draft`、`content_sha256` 和 `draft`。完全相同的内容重试返回原结果。相同键提交另一份有效草稿（包括改变步骤顺序）返回 409 和 `HTTP_SCENARIO_DRAFT_VERSION_CONFLICT`，保留首个提交。缺失、损坏或场景存储不可用分别返回 404 / `HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND`、500 / `HTTP_SCENARIO_DRAFT_VERSION_CORRUPT` 或 503 / `HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE`。发布校验失败沿用校验入口状态和固定错误码。

SQLite 与 PostgreSQL 沿用已存在的不可变版本行模型。PostgreSQL 部署先应用 `0015_http_scenario_drafts`。在隔离的两种存储上通过控制面入口验证精确重试、并发冲突、跨项目引用及访问拒绝、错误提交留空、目标 API 更新后原引用与顺序不变，以及控制面重启后固定版本读回。
