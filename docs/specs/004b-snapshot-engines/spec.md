# S004-B：HTTP 快照与参数行的双引擎执行切片

范围：只在受控 loopback Go Mock 上执行，单用户、1–20 次有限请求。输入为 S002 冻结 Snapshot、S003 已分配 RowReader、可信 SecretResolver 和可选版本匹配 RuntimeSigner。输出为引擎原生请求/失败计数及不含请求值的清单。不是产品 Runner 或正式密钥服务。

## 验收契约

| ID | 条件 |
|---|---|
| E01 | 项目不匹配、无 SecretResolver、签名器不匹配、变量缺失均在启动引擎前失败 |
| E02 | 每条分配行只渲染一条请求；path/query/JSON body、Bearer 和签名顺序遵守 S002 |
| E03 | k6、Locust 直接访问 Mock；业务状态与类型严格的 JSON 路径值断言各产生一次成败计数 |
| E04 | Mock 逐条核对 method、URI、指定 header 和 body 的长度帧 SHA256；签名存在时独立验证 HMAC；不回显请求内容 |
| E05 | 运行时请求内容只通过同进程一次性 loopback 内存端点传给引擎；不写脚本、配置、环境、命令行、日志或清单 |
| E06 | 取消/超时/输出超额沿用进程组监督；缺失摘要不伪造计数 |
| E07 | 不支持的 URL/方法/超时/重试/重定向/TLS/超大 body/危险 framing header 显式拒绝 |

本切片仅支持 HTTP 127.0.0.1 fixture、GET/POST、3 秒连接与请求超时、关闭重试和重定向；不认证真实服务的 HTTPS/HTTP2、RPS/TPS、分布式、租约恢复、持续 Secret 刷新或容量。loopback 内存端点依赖受信任的本机进程边界，不能作为多租户生产密钥隔离方案。
