# B02 受控 HTTP 单请求调试

`POST /api/v1/projects/{project_id}/http-request-debug` 接收 URL/cURL 草稿字段 `{request_id, source}`，并支持可选的 `expected_status`。复用项目编辑授权、64 KiB 正文上限、草稿解析和 S002 渲染。未认证或无编辑权限的调用在读取正文前被拒绝。

运维通过 `PTS_HTTP_DEBUG_FIXTURES_FILE` 配置可调试项目，每项目一条。文件为 JSON 数组，例如：

```json
[{"project_id":"sandbox","port":3010,"path":"/v1/verify","namespace":"b02-local"}]
```

目标由该配置拼成 `http://127.0.0.1:<port><path>?namespace=<namespace>`，路径仅支持既有 Mock 的 `/v1/echo` 和 `/v1/verify`。草稿的渲染地址必须与该目标完全匹配。匹配后客户端仍使用服务端生成的地址。项目未配置或目标不匹配时返回 403，且不建立连接。部署者只为受控 Mock 配置端口；同端口须由该 Mock 独占。

每次调用最多发送一次 GET 或 POST，仅转发草稿的 Accept、Content-Type 和 S002 渲染的 JSON 正文。HTTP 客户端禁用代理、重试、跳转，连接上限 1 秒，等待响应头总上限 3 秒。HTTP 响应返回 `{method, status_code, elapsed_ms}` 并标记 `Cache-Control: no-store`。耗时从开始尝试请求到收到响应头，包含失败或跳转状态码时也不读取响应正文。结果不含 URL、请求或响应头、正文、凭据或跳转地址。传输失败返回固定 502 错误码，超时返回固定 504 错误码。

## 响应断言

`expected_status` 沿用 S002 快照引擎的状态码等值断言，接受 100–599 的严格整数。配置该字段时，调试接口收到响应头即以 HTTP 200 返回原结果摘要和布尔字段 `assertion_passed`。目标状态码等于预期值时为 `true`，否则为 `false`。省略字段时继续返回原结果摘要。断言只比较 HTTP 状态码，响应头值、正文和预期值均不返回。

无效 JSON、重复键、未知字段以及越界或类型错误的预期值（含 `null`）均返回固定的 422 `HTTP_REQUEST_DRAFT_INVALID`，并在发请求前拒绝。64 KiB 上限应用于含断言的整个提交。未收到响应头时仍返回固定的 502 `HTTP_DEBUG_TRANSPORT_FAILED` 或 504 `HTTP_DEBUG_TIMEOUT`。

草稿编辑与 SecretRef 绑定使用独立的[编辑入口](../b02-http-draft-edit/spec.md)。资产保存使用独立的[草稿版本入口](../b02-http-draft-assets/spec.md)。正式运行待后续交付。[P02 浏览器入口](../p02-browser-http-debug/spec.md)已通过本机 Go Mock 单请求断言回归。独立团队成员 60 秒配置及整体验收仍为 `NOT_RUN`。
