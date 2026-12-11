# S004-B 设计

`prepare_batch` 在创建进程前检查项目、能力和输入范围，依序从已分配 RowReader 消费有限行，并逐行调用 S002 `prepare_request`。密钥解析与签名在该调用内完成。PreparedBatch 将请求列表隐藏于 repr；公开清单只含 snapshot digest、DatasetRef、run ID、行号、引擎和数量。

`run_batch` 启动绑定 127.0.0.1 的一次性内存 HTTP 端点，k6 在 `setup()`、Locust 在模块初始化时取批次。原生脚本只包含计数和端点地址，目标 HTTP 请求由引擎直连 Mock；配置获取不计入业务请求。POSIX 监督进程仍按总输出字节预算停止，但不落盘任何子进程 stdout/stderr 内容，避免引擎错误栈泄漏请求。摘要只写三字段 `engine/requests/failed` 并复用严格校验。

Mock 的 `/__admin/expect` 只接收每条预期请求的 SHA256，`/v1/verify` 对 method、原始 RequestURI、Authorization、Content-Type、X-Fixture-Signature 和 body 计算长度帧摘要，并可验证 fixture HMAC。`/__admin/verification` 只报告收到/匹配/不匹配数。测试密钥和行值不写 Mock 日志，也不出现在报告。此摘要比对用于验证传输准确性，不是实际用户凭证机制。
