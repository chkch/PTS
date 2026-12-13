# B02 受控 HTTP 单请求调试

`POST /api/v1/projects/{project_id}/http-request-debug` 接收与 URL/cURL 草稿入口相同的 `{request_id, source}` JSON。复用项目编辑授权、64 KiB 正文上限、草稿解析和 S002 渲染。未认证或无编辑权限的调用在读取正文前被拒绝。

运维通过 `PTS_HTTP_DEBUG_FIXTURES_FILE` 配置可调试项目，每项目一条。文件为 JSON 数组，例如：

```json
[{"project_id":"sandbox","port":3010,"path":"/v1/verify","namespace":"b02-local"}]
```

目标由该配置拼成 `http://127.0.0.1:<port><path>?namespace=<namespace>`，路径仅支持既有 Mock 的 `/v1/echo` 和 `/v1/verify`。草稿的渲染地址必须与该目标完全匹配。匹配后客户端仍使用服务端生成的地址。项目未配置或目标不匹配时返回 403，且不建立连接。部署者只为受控 Mock 配置端口；同端口须由该 Mock 独占。

每次调用最多发送一次 GET 或 POST，仅转发草稿的 Accept、Content-Type 和 S002 渲染的 JSON 正文。HTTP 客户端禁用代理、重试、跳转，连接上限 1 秒，等待响应头总上限 3 秒。HTTP 响应返回 `{method, status_code, elapsed_ms}` 并标记 `Cache-Control: no-store`。耗时从开始尝试请求到收到响应头，包含失败或跳转状态码时也不读取响应正文。结果不含 URL、请求或响应头、正文、凭据或跳转地址。传输失败返回固定 502 错误码，超时返回固定 504 错误码。

草稿编辑与 SecretRef 绑定使用独立的[编辑入口](../b02-http-draft-edit/spec.md)。调试范围为回环 Mock 的结果摘要。结果断言、资产保存和正式运行留待后续交付。P02 的 60 秒配置与实际请求/断言验收仍为 `NOT_RUN`。
