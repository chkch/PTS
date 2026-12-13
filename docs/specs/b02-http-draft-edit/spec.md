# B02 HTTP 请求草稿编辑和 SecretRef 绑定

`POST /api/v1/projects/{project_id}/http-request-drafts/edit` 校验并返回编辑后的完整草稿。客户端可以直接回传 URL/cURL 导入返回的 `{spec, config}`，在其中编辑 S002 请求方法、origin、路径、查询、JSON 正文和 API 层请求头。请求 ID 沿用 `spec.request_id`；项目以已授权路由为准，`spec.project_id` 必须匹配。草稿由客户端持有，成功返回规范化结果和 `Cache-Control: no-store`。

- 复用导入的项目编辑授权、64 KiB JSON 正文上限及固定错误码。授权先于读取正文。拒绝多余字段、重复 JSON 键、配置中非空的鉴权、签名和传输设置，以及带凭据或路径的 origin、无效路径和模板表达式。
- 复用 S002 Header，名称归为小写。同一草稿内大小写不同的重复名称被拒绝。`Host`、`Content-Length` 与 `Transfer-Encoding` 由传输层持有。可添加或替换普通 Header，省略即可从草稿移除。`value: null` 沿用 S002 tombstone 语义。
- S002 内置敏感头和显式标记 `sensitive: true` 的头禁止明文。使用 `"value": {"secret_id": "test-key", "version": 2}` 绑定固定版本的 S002 SecretRef。返回值只包括引用。不合规输入仅返回固定错误码，服务端不记录请求正文。
- 编辑只验证草稿与引用结构，既不查找或解析密钥，也不保存、渲染发送或连接目标。密钥访问沿用 S002 后续运行时的项目授权检查。受控调试继续只接收 URL/cURL 导入请求，目标及传输约束沿用既有服务端配置。

## 验收

从真实控制面 ASGI 入口验证跨项目和只读角色在读取正文前被拒绝、草稿往返和普通头编辑、敏感头明文拒绝与合法引用保留、无效输入和错误脱敏、无网络调用。受控调试回归使用服务端固定的回环 Mock 和合成数据。P02 及 P15–P18 仍需独立验收。
