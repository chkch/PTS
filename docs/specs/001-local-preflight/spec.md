# S001：本地执行预检与共享宿主预算

状态：实施中。需求基线 `AI-Performance-Platform-V1.2.md`，提交 `a55fee510a49d07a9e0438df42b5e0f962656cab`。

## 来源与边界

对应 FR29/FR31、§5、§6.2、§12、§19.2、§19.8；为 P26、MAC02/MAC03 提供基础行为测试，不代表这些完整验收项已通过。

预检消费可信服务端资源快照和已编译的保守负载上界，返回可解释的阻塞原因及资源余量，不发流、不分配租约、不承诺执行成功。RPS 是请求/秒；TPS 必须先由后续编译器转换为请求负载上界，禁止直接等同 RPS。多步骤、动态/原生脚本若无法得到可靠上界，不得由调用者猜测后用于正式执行。

本切片不实现 RBAC、目标白名单、审批、引擎能力矩阵、租约事务、运行期压力监测、进程启动、HTTP API 或 UI。`allowed` 仅指本切片资源检查通过，不是目标授权或正式启动许可。后续所有前置验证及原子租约提交仍必需。

## 输入与信任边界

- `RunRequest`：run_id、时长、OS/arch、请求执行模式，以及按 node_id 划分的 placements；每个 placement 声明正数 CPU 毫核、内存 bytes，非负有限 request_rps、非负整数 connections。
- `ResourceState`：服务端认证的 HostBudget / NodeBudget 及未释放 reservations。宿主 ID、能力、容量及环境上限不能取自用户/Agent 请求；未知容量、未知宿主/节点拒绝。失联未确认停止的租约仍计入，不能按过期时间自行忽略。
- 本地安全配额每 run 及每宿主均为 500 RPS、1000 WS；每 run 最长 1800s。环境限制取更严格值，不可由请求覆盖。本切片暂不支持探索负载批准；待审批模型实现再增加服务端策略入口。
- 严格 JSON 数据契约：未知字段、数字字符串、bool 代替数字、NaN/Infinity、负数、空 ID、空 placements、重复节点/宿主定义、重复 placement 均拒绝。
- reservations 按实际活动分片逐条求和；同一 run 在同宿主/节点有多份 reservation 时，max_active_runs 按唯一 run_id 计数。已存在 run_id 拒绝再次估算新增分配，幂等重试由后续领域层对账。

## 验收条件

| AC | Given / When / Then | 自动化测试组 |
|---|---|---|
| AC01 | 空闲且兼容节点；请求等于本地或环境边界时通过，超过 RPS/连接/时长任一界限时 QUOTA_EXCEEDED | test_local_limits*, test_environment_limits*, test_run_total* |
| AC02 | 两个逻辑节点共享宿主；累计 CPU/内存/RPS/连接超过该宿主任一预算时拒绝，不能把每节点容量当独立硬件 | test_shared_host* |
| AC03 | 多个物理宿主；分别计算余量，同一 run 的总负载仍检查每 run 配额 | test_distinct_hosts*, test_run_total* |
| AC04 | 节点资源耗尽或活动任务上限已满；拒绝，恰好用尽允许 | test_node*, test_active_runs* |
| AC05 | 未知/不健康节点、不兼容 OS/arch/mode；明确拒绝，不自动降级 | test_placement* |
| AC06 | 非法字段或无法验证的资源快照；拒绝解析，不能带着不完整账本放行 | test_invalid*, test_state* |
| AC07 | 同一输入重复预检；结果稳定，输入及 reservations 不变，余量表示本次分配后的宿主状态 | test_preflight_is_pure* |
| AC08 | 多个阻塞原因；全部返回稳定排序，包含 code、scope、resource、requested、limit，allowed=false | test_all_blockers* |

错误语义：QUOTA_EXCEEDED 对应 429；INSUFFICIENT_RESOURCES/RUNNER_UNAVAILABLE 对应 503；ENGINE_CAPABILITY_UNSUPPORTED 对应 422；STATE_CONFLICT 对应 409。当前仅返回领域数据，不启动 Web 服务，也不把这些映射冒充已实现 REST 接口。
