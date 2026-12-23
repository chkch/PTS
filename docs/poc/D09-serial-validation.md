# D09 串行正式执行验证

## S01 步骤身份 RPC

新增 `AuthorizeSerialConnection` 与 `SerialStepIdentity`，只做当前步骤重检。请求绑定 command/fencing token、完整串行计划摘要、1–100 的确切步骤序号及步骤摘要；节点由 mTLS 证书取得，客户端不能指定身份。Gateway 调用既有 PostgreSQL `recheck_staged_serial_step`，在原项目/租约锁下读取可信暂存身份，从固定场景重新推导，复核单快照和完整串行审批、当前成员及租约有效期。相同快照在两个位置出现时，摘要相同也不允许换序号。

能力默认关闭。`create_server(serial_step_nodes=...)` 与 CLI `--serial-step-nodes` 的节点必须属于 `published_job_nodes` / `--published-http-nodes`，且启用正式计划。不提供节点清单时 RPC 拒绝。Runner 无法通过 RPC 新增或换绑步骤；可信身份仍由服务端内部暂存操作创建。现有单快照协议及执行方式保持原契约。

Go `RunnerGateway.AuthorizeSerialStep` 验证字段并在最多 5 秒内传输确切身份，保留服务器拒绝。它仅返回一次授权检查结果；真正串行执行必须在每次目标连接时重查，并继续固定 origin/IP/端口检查。S02/S03 尚未接入，不能将本切片称为完整串行执行。

增量证据在 `.local/delivery/d09-s01`。协议描述符比较确认原 18 消息、3 枚举、6 RPC 定义完全一致，只增加两消息和一个 RPC。Go race 新增 2 个顶层/6 个子例通过，包含精确线传、服务器第二次撤权拒绝及非法参数在发送前拒绝。真实 PG/mTLS 首组 2 例通过（4.16 秒）；其余 21 例通过（28.13 秒），再加强已注册 peer 节点拒绝及同连接首个授权后撤销审批两例通过（4.08 秒）；合计 24 个新增保留用例有通过结果。旧 Secret 授权与旧 Gateway 身份回归 2 例通过（5.62 秒）。Ruff 155 文件、diff 检查和 wheel/sdist 构建通过。测试不解析或访问业务目标，不写入合成完成或指标。

初次测试收集误用了不存在的模型模块名，已改为 `http_spec.scenarios`，保留原错误日志；仅重试对应选择器。

## 尚待完成

S02 需要实际 Runner 的有界响应提取、事务内变量作用域与逐步执行；S03 需要公开固定串行计划的预留/命令绑定、事务指标、失败策略、参数耗尽及独立进程整链。D09 保持进行中。原离线合成 Bearer 仍不能用于正式执行。
