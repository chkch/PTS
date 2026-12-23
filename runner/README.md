# PTS Native Runner

正式 Runner 源码位于此目录，Go module 为 `github.com/chkch/PTS/runner`。旧 `poc/native-executor` 已迁移，历史验证记录中的旧路径对应当时提交，不再作为现行构建入口。HTTP/WS 实验 Mock 仍位于 `poc/mock-services`。

从仓库根目录执行：

```bash
make native-test GO_BIN=/path/to/go
cd runner
go build ./cmd/pts-runner ./cmd/lease-supervisor ./cmd/runner-issue
```

Go 版本、依赖与根目录 CI 保持一致。`lease-supervisor` 提供受监督进程组和硬 TTL；`runner-issue` 供管理员离线批准 CSR 后签发节点证书。库中的注册、控制流、数据集、固定计划与逐连接重检继续复用现有契约。

本次只迁移布局、导入和生成选项，protobuf 字段及 RPC 未变。Python/Go 绑定一同重新生成；旧模块导入方需要更新路径。D08 J02新增 `pts-runner --config` 预置节点启动入口，构建和部署见[运行说明](../docs/operations/native-runner.md)。一行引导、容器执行与完整指标/结果闭环仍按[交付计划](../docs/plans/delivery-readiness.md)实施。

Native 执行只用于可信工作负载。部署仍须专用 Runner CA、节点绑定、持久执行根目录、审批与租约校验；目录迁移不解除现有执行限制。证书操作见[签发与轮换](../docs/specs/005n-runner-ca/operations.md)。
