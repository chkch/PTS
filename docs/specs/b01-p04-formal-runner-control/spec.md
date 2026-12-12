# B01 / P04 正式 Runner mTLS 控制流

- Gateway 仅在配置共享成员目录、且 Runner 在 mTLS 控制流声明正式计划能力时发送正式命令。命令携带固定快照、分片输入、计划摘要和规范 origin。旧客户端、普通通知及普通命令确认维持原有语义。
- Runner 使用本地可信配置为每个 origin 指定精确 IP/端口，构造绑定命令的 HTTP 客户端。连接授权使用同一 mTLS 身份、命令 ID、fencing token 和计划摘要。Gateway 调用 PostgreSQL，在拨号前核对当前成员、审批和有效租约。目录或账本不可用时拒绝发起连接。目标校验失败、TLS 失败和重定向均拒绝继续。
- 正式处理器在控制会话和租约期限内同步运行。Runner 在开始处理前以专用执行目录独占领取 fencing token。断线或重启后重放已领取命令时仅确认投递，避免再次发流。ACK 表示投递已处理或此前已领取。ACK 后关闭该命令的连接授权。被中断的已领取命令由既有停流和租约回收流程处理。
- 测试使用独立 PostgreSQL、真实 mTLS Gateway 和本地回环 HTTP 目标。覆盖旧客户端隔离、节点和 fencing token 绑定、暂存后撤权、未获批地址、重定向、允许请求和 ACK 后拒绝。

## 配置

先升级 PostgreSQL 到 `0012_formal_runner_receipts`。Gateway 和命令 Worker 使用同一 `PTS_PROJECT_MEMBERS_FILE`。确认节点证书绑定后，可在 Gateway 设置 `--enable-formal-plans` 启用正式投递和连接授权。

Go 调用方将设备侧信任的 `map[string][]netip.AddrPort` 传入 `FollowPlanCommands`。键使用计划的规范 origin，比如 `https://shop.example:8443`，值为预先配置的数字端点，比如 `192.0.2.20:8443`。调用期间配置须保持不变。处理器用回调提供的 `TargetClient` 发起目标请求，并在返回前关闭响应体。保留节点专用执行根目录，供同一账本的同一节点跨进程重启使用。[固定计划渲染](../b01-p04-pinned-plan-rendering/spec.md)说明回调如何准备分配行对应的 HTTP 请求。
