# S001 技术设计

使用单 Python package，源码在 `apps/platform/src/pts_platform`；统一 Python 3.12 与根 `uv.lock`，后续控制面各进程共享 workspace，不引入第二套 Python 锁文件。

Pydantic 不可变模型、禁止 extra；集合使用 tuple 以防冻结模型中仍有可变列表。服务为纯函数 `estimate_resources(request, state)`，结果为 `PreflightResult(allowed, blockers, hosts)`。模型拥有稳定 JSON Schema；schema 可通过 model_json_schema() 导出，暂不冻结完整 Test Spec DSL。

服务端 state 校验唯一节点/宿主、每个节点的认证宿主存在、所有 reservation 引用已知节点。调用方不得把该快照模型直接作为公共 REST 请求体。新增请求 run_id 与未释放 reservation 冲突时返回 STATE_CONFLICT，不能自动扣除旧配额。任务数量按 distinct run_id，CPU/RAM/负载按全部分片求和。

算法：校验放置能力 → 汇总本次跨节点 run 总负载 → 检查本地与环境上限 → 按节点和宿主分别合并全部保留 reservations 与本次 placements → 比较 CPU、RAM、负载和任务数 → 返回余量与完整原因列表。检查使用严格 `>`，等于上限可通过。宿主配额比较 min(local, environment, host)；节点 CPU/RAM/任务限额独立于宿主。负载内部使用 Decimal 从 JSON 数值的十进制表示求和，避免 0.1 + 0.2 的边界误判；JSON 输入必须为有限数。

这只是无副作用 estimate，不防 TOCTOU。正式调度必须在 PostgreSQL 事务中锁定宿主与节点预算、读取全部占用并重做同一校验，再提交 lease + fencing token + Outbox；不得凭缓存 estimate 直接启动。已过期但尚未确认停流/缓冲期结束的资源仍保留。持久化与并发验证安排下一切片。

实现决策：未知指标/能力不自动降级；本地探索提高配额在审批模型完成前一律不接受；本切片不装引擎、数据库或 Docker，不执行任何外部目标请求。以环境配额和宿主总预算保护后续 Native/Container/Kubernetes 执行适配。
