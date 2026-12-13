# B02 URL/cURL 请求草稿

POST `/api/v1/projects/{project_id}/http-request-drafts` 接收 UTF-8 JSON 对象，其中 `request_id` 是草稿请求标识，`source` 是绝对 HTTP(S) URL 或单条常用 POSIX cURL 文本。沿用控制面项目编辑授权，先校验权限，再读取最多 64 KiB 的正文。成功返回 `{spec, config}`，对应 S002 的 `HttpRequestSpec` 和 API 层 `HttpConfig`。项目 ID 来自路由，草稿可进入现有配置解析器。本入口只解析内存中的文本。

- 绝对 URL 默认 GET。拆分 origin、路径和查询，保留重复参数的顺序及空值，按 S002 规则解码和重新编码查询。路径保留已有百分号编码。
- cURL 支持一条 URL、`--url`、`-X/--request`、`-H/--header`，以及一份 JSON 正文（`-d/--data`、`--data-raw`、`--data-binary` 或 `--json`）。正文默认 POST，显式方法优先。`--json` 默认添加 JSON Content-Type 和 Accept，其他正文选项沿用 cURL 的表单 Content-Type 默认值，显式 Header 优先。S002 将 JSON 正文规范化。
- 支持 POSIX 单引号、双引号、字符转义和反斜杠续行。拒绝 Shell 展开或操作符、文件或标准输入引用、多 URL、cURL URL 通配展开、未知选项、重复或空 Header、Host/Content-Length/Transfer-Encoding 覆盖、S002 模板表达式和无法用 S002 表达的请求。URL 内嵌凭据和 S002 已知明文敏感 Header 被拒绝，可在[编辑入口](../b02-http-draft-edit/spec.md)为敏感 Header 绑定 SecretRef。
- 失败响应使用固定错误码。无凭据为 401，无项目编辑授权为 403，不支持正文格式为 415，超限为 413，无效输入为 422。导入不会保存资产、访问目标、调用 Shell/cURL 或启动执行。

P02 的 60 秒配置与正确请求/断言验收仍待完成。
