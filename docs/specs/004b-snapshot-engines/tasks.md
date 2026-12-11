# S004-B 任务与循环

- [x] Red：先写 Snapshot + RowReader 批次契约测试，观察缺少模块而失败；再实现项目、能力、秘密与断言预检。
- [x] Red：先写 Go 逐条 wire 校验测试，观察缺少摘要计算；再实现注册、核验和不回显计数。
- [x] 实测 k6/Locust 成功与断言失败各两条；Mock 独立核对 8 条请求的 URI、Header、Body 和签名，扫描产物无测试秘密。
- [x] 进程输出丢弃模式测试，保留输出上限；CI Linux/macOS 新增原生回归入口。
- [ ] 下一切片：Go Native Executor 生命周期、本地 TTL/停止、统一指标 SDK；随后 PG 原子租约。需产品服务端授权与租约后才可面向真实业务执行。
