# P02 浏览器 URL/cURL 导入与状态码断言

启用受控 HTTP 调试配置的控制面在同源 `GET /http-request-debug` 提供页面。项目编辑者在页面填写项目 ID、项目访问令牌及 URL 或单条 cURL，然后导入。草稿通过现有授权 REST 入口解析。页面显示导入的 GET 或 POST 方法，不回显目标、查询、请求头或正文。导入阶段 Go Mock 请求数为零。

用户填写 100–599 的三位十进制状态码并点击「发送一次」。页面向现有调试入口重提本次导入的请求，并提交预期状态码。收到摘要后显示方法、实际状态码、耗时和「断言通过」或「断言不匹配」。失败响应只显示固定错误消息，清除旧结果。修改项目、凭据或源文本后须重新导入。修改预期状态码时清除旧断言结果。

## 设计

FastAPI 提供静态页面、样式和脚本。两个数据请求使用同源 POST 和既有 Bearer 授权。页面将输入视为文本，禁止表单导航、跨源连接及嵌入。输入区在提交导入时清空，已导入文本和掩码凭据只在当前页面使用。页面不通过 URL、持久浏览器存储或控制台传递输入。调试目标、超时、脱敏与单请求限制由[现有控制面](../b02-controlled-http-debug/spec.md)执行。同一页面的草稿保存与固定版本读取见[浏览器草稿版本规格](../b02-browser-http-draft-versions/spec.md)。

## 任务与验收

1. 在现有控制面入口运行真实浏览器回归，观察页面缺失。
2. 提供页面并重跑。用独立的本机 Go Mock 命名空间验证 URL GET 和 cURL JSON POST。每个有效场景一次调试请求，使用预注册的请求摘要核验方法、路径、查询和适用的正文及头字段。用状态码 200 和 201 配置覆盖通过和不匹配。
3. 用合成数据验证未认证、只读、跨项目、明文敏感头和目标不匹配的拒绝。浏览器只连接控制面。受拒场景对 Mock 零请求。
4. 保留 P02 独立团队成员 60 秒配置和整体验收为 `NOT_RUN`，直至取得独立证据。

准备 Go 1.27.5 与 Chromium 后，在仓库根目录运行以下命令。

```sh
make mock-build GO_BIN=/absolute/path/to/go
PTS_TEST_CHROMIUM=/absolute/path/to/chromium UV_CACHE_DIR="$PWD/.local/uv-cache" \
  uv run --locked --with playwright==1.66.0 --with uvicorn==0.56.0 pytest -q tests/browser
```

## 回归记录

- 基线 `3809d96` 上，三个 Chromium 场景在访问页面时收到 HTTP 404。
- 实现后，Chromium 156、Playwright 1.66.0、Uvicorn 0.56.0 与 Go 1.27.5 上三个场景通过。URL GET 与 cURL JSON POST 各有一次匹配预注册摘要的请求，导入和拒绝场景均为零。实际 HTTP 200 对预期 200 显示通过，对预期 201 显示不匹配。浏览器网络拦截器未记录对控制面之外的连接尝试。
- 独立团队成员 60 秒配置和整体验收为 `NOT_RUN`。
