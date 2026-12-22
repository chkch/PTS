# S004-G 设计

`ChainSpec` 新增两个映射。`headers` 是公共请求头，`step_headers` 以步骤为键，值是该步骤的覆盖：字符串是覆盖值，null 表示去掉。校验把名称统一成小写后检查唯一性，并拒绝引擎管理的请求头。`header_plan` 以规范大小写给出每一步发送哪些请求头：先取公共请求头，再用该步骤的覆盖替换，结果为 null 的即不发送。

`effective_headers` 先将每层的名称转为规范大小写，再按步骤处理覆盖和删除。`compile_chain` 和 `header_plan` 共用这份结果，避免 JavaScript 把大小写不同的同一 HTTP 请求头当成两个键。脚本里的 `call` 最后合入引擎提供的凭证和正文类型。

Go HTTP Mock 的 `Faults` 新增 `WatchHeaders`，配置时统一成规范大小写并拒绝重复。`decide` 在链路每一步的请求上，对每个被监视的请求头判断它是否存在且非空，累计到 `Counts.Chain.Headers`，键是步骤和规范化的名称；一步第一次出现时，每个被监视的请求头都先记为 0，这样「没有发送」和「没有记录」可以区分。

`judge_chain` 在逐步核对请求数之后核对请求头：遍历 `header_plan`，取 Mock 的计数。缺失的计数说明 Mock 没有监视这个请求头，判为 INCONCLUSIVE；计划发送的请求数量应等于该步骤的请求数，计划去掉的应为 0，否则判为 FAIL `HEADER_INHERITANCE`。没有配置请求头的运行不产生核对。

`scripts/engine-load-p07.py` 的链路一组增加 `order-chain-headers`：公共请求头 `X-Tenant` 和 `X-Trace`，查询去掉 `X-Trace`，撤销把它改为另一个值，Mock 监视这两个请求头。
