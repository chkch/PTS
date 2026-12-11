# S005-H 设计

共享 protobuf 定义位于 `proto/pts_platform/runner_proto/runner.proto`。Python Gateway 使用 gRPC 服务端 mTLS，从传输认证上下文提取并哈希叶证书。一个节点可绑定多个指纹，供证书滚动更换时交叠使用。运行前配置服务端密钥、证书链、Runner 客户端 CA 和指纹映射。客户端用 Gateway CA 及服务名验证服务端。

Gateway 从认证证书反查节点。仅注册请求带节点声明，查询和确认直接使用认证得到的节点。分页使用单调递增的 fencing token，单次最多返回 128 条。到达末页后结束这次扫描，下次重连从零重新查询。复用 PostgreSQL 账本的事务检查，截止时间用 protobuf Timestamp 传输。

Go 客户端每次对账先注册，逐页调用本地 Executor 的 `ConfirmLeaseStopped`，对已确认的租约调用 Gateway。无法完成的 RPC 向调用方返回错误，允许调用方以新上下文重试。已关闭的租约从查询结果中消失；本地缺少任务记录或记录尚未终止时跳过。

## 运行和生成绑定

应用 PostgreSQL 迁移并预置节点后，设置 `PTS_POSTGRES_DSN`，再启动 Gateway。映射文件使用 JSON 对象，键为叶证书 DER 的小写 SHA-256 十六进制指纹，值为 `runner_nodes.node_id`。客户端 CA 应专用于 Runner 身份。

```sh
uv run --locked python -m pts_platform.runner_gateway \
  --server-key gateway.key --server-chain gateway.pem \
  --runner-ca runner-ca.pem --certificate-nodes runner-nodes.json
```

Go Runner 从存活的 Executor 调用 `NewRunnerGateway` 和 `Reconcile`。重连时继续使用同一个 Executor 实例及新的超时上下文；进程重启后的新实例不会为未知任务确认停流。

用 `grpcio-tools` 锁定版本生成 Python 绑定。Go 插件版本为 `protoc-gen-go@v1.36.10` 和 `protoc-gen-go-grpc@v1.6.0`，生成时应在 PATH 中。

```sh
uv run --locked python -m grpc_tools.protoc -I proto \
  --python_out=apps/platform/src --grpc_python_out=apps/platform/src \
  --go_out=poc/native-executor \
  --go_opt=module=github.com/chkch/PTS/poc/native-executor \
  --go-grpc_out=poc/native-executor \
  --go-grpc_opt=module=github.com/chkch/PTS/poc/native-executor \
  proto/pts_platform/runner_proto/runner.proto
```
