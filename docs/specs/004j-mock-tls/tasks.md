# S004-J 实施任务

- [x] Red/Green：两种 Mock 的 `-tls` 模式。Go 回归覆盖受信任的客户端被服务、不信任根证书的客户端和名称不符的客户端在握手中被拒绝、明文访问 TLS 端口被回 400，以及这三种连接都不计入握手数。
- [x] `LoadSpec`、`ChainSpec` 和 `WsSpec` 的 TLS 目标；运行器对根证书的核对、落盘和环境变量；三个判定的 `TLS_TRUTH_MISMATCH`；`run_process` 的附加环境变量。
- [x] 真实 k6 在本机执行 https 的 echo 负载、https 的订单链路和 wss 的连接与消息各 3 次，并确认引擎没有根证书时被拒绝：[验证记录](../../poc/S004J-validation.md)。
- [x] `scripts/build-k6-go127.sh` 用 Go 1.27.5 构建 k6 2.4.0，TLS 配置在它构建的二进制上运行。
- [ ] 官方 k6 发布以 Go 1.27 或更高构建的 macOS 二进制后，用它替换 `.local/bin/go1.27/k6` 并删除构建脚本。
- [ ] 在 CI 的引擎作业中接入两个门槛的 TLS 分组。接入前先在 Linux 运行器上确认锁定的官方二进制读取 `SSL_CERT_FILE`。
- [ ] FD、RSS、Linux 密度和每秒 500–2000 个连接的建连速率仍需一台 Linux 主机。

## 验证结果

- 新增 7 项 Python 回归并通过：TLS 目标被接受、根证书在走 TLS 时必需而在明文时不得携带、内容必须是 PEM、附加环境变量只接受字符串映射并到达引擎，以及三个判定对 Mock TLS 计数的核对。默认 Python 回归 838 项通过、264 项跳过，Ruff、格式检查和 Python 构建通过。
- Go HTTP Mock 的 16 项和 WS Mock 的 13 项回归在 Docker 的 Go 1.27.5 中以 `-race` 连续 10 次通过。
- 本机真实 k6 的三次 TLS 运行各重复 3 次均为 PASS：https 的 100 RPS echo 负载和每秒 50 条订单链路的稳态偏差为 0，wss 的 100 个连接 100 msg/s 的稳态偏差不超过 0.08%；Mock 记录的握手数为 12、24 和 102，所有请求的协商版本都是 TLS 1.3。改动后 P07 的 18 个配置和 P10 的 21 个配置全部重新运行并通过。详见[验证记录](../../poc/S004J-validation.md)。
