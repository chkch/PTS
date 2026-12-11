# S005-N 任务

- [x] 先覆盖签发、身份覆盖、续期、无效 CSR 和不合格 CA。实现前签发测试因缺少入口失败，实施后通过。
- [x] 实现离线签发命令及 Gateway 配置操作说明。
- [x] 验证控制与遥测 Gateway 接入，更新追踪矩阵与循环检查点。

## 验证记录

- Linux AMD64 使用 Go 1.27.5 通过 `make native-test` 竞态测试，覆盖证书用途、有效期、指纹、续期和无效签发请求。
- 在 Linux AMD64 按部署指南生成 OpenSSL CA 及两份独立 CSR，使用签发命令生成新旧证书。真实控制和遥测 gRPC Gateway 在 loopback 上通过注册、上传及双指纹重叠验证。注册时冒用节点返回 `PERMISSION_DENIED`。两个 Gateway 以更新后的映射重启后，旧证书的两个 RPC 均返回 `UNAUTHENTICATED`，新证书继续可用。账本和遥测存储使用测试替身。
- `make check` 通过 369 项 Python 测试并跳过 42 项数据库测试。Ruff 和 `uv build` 通过。
