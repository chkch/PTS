# S005-N 设计

在 Go Native Executor 模块中加入独立的 `runner-issue` 命令。使用 Go 标准库验证专用自签名 CA 与 CSR，使用随机 X.509 序列号签发叶证书。证书主题来自管理员指定的节点，扩展由签发程序固定。输出一份 JSON，包含 PEM 证书和可合并到现有配置的指纹映射。

两个 Gateway 仍用 TLS 验证证书链，再按叶证书 DER 的 SHA-256 指纹识别节点。配置在进程启动时加载，按部署规程滚动更新。Runner CA 私钥只在签发机使用，Runner 私钥留在 Runner 主机。

[签发和轮换操作](operations.md)
