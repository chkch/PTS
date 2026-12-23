# 持久接续摘要

用户要求：任务结束保存压缩摘要并直接进入下一任务，直到全部完成；任务内仅增量测试，多任务后扩大回归；只有一台主机，其他环境跳过且不计PASS。同步目标仍为chkch/PTS main，禁止强推。

当前：D01/D02/D03/D05/D06/D07完成（D07本地身份模式），D04部分验证、不可认证。D08进行中：需公开正式HTTP任务→PG预留→真实Go Runner→指标→结果闭环，不能把原型替代正式执行。D09及后续任务依delivery-readiness.md逐项执行。尚有大量工作，禁止宣称全部完成。

D07：基线e8f8416。新增identities.py和secrets.py；身份动态读取、enabled/expires_at；session/projects API；PG审批CLI及分页只读查询；正式runtime启用durable_approvals并拒绝文件审批；SecretProvider绑定完整plan、每次复核身份和PG审批，不提供HTTP Secret读取。47个新保留例有通过证据，相关增量见.local/delivery/d07/*.log和docs/poc/D07-access-validation.md。Ruff142文件与构建通过。批次回归待D08相关切片后执行。

当前环境为重建后checkout：/workspace/PTS，uv已sync。临时Docker PostgreSQL17.12名称pts-d07-postgres，本机55437，fixture DSN postgresql://pts_test:pts_test@127.0.0.1:55437/pts_test，每例随机schema清理，交付后停止该任务容器。Docker明确使用unix:///var/run/docker.sock。旧scratch工具/证据不存在，不能伪称可下载。D06远端两workflow已success。

D07已同步main c6976e5。D08 J01完成17例，代码jobs.py+控制面/运行配置，共用Native能力检查，批次270通过，原工具链跳过20例已以Go1.27.5全部补过；Go发布隔离25含子例通过，后续OpenAPI/表损坏/热更配置3例增量通过。下一步同步J01并直接继续J02。正式代码runner/；目前没有runner-agent通用CLI，仅lease-supervisor/runner-issue与库执行。scheduler.reserve_dataset_plan和PostgresLeaseStore.reserve_execution_plan已有完整授权、租约、Outbox/固定计划绑定，优先复用。现有Go formal_worker没有指标接收闭环，须实际补齐。pg测试tests/integration/test_dataset_postgres.py和test_postgres_leases.py包含大量正式delivery/recheck验证，可针对变更选择，勿每次跑全量。

D08 J01不开放额外发布执行能力，result=pending。J02不能仅移除旧限制：现有Go handleFormalCommand拒绝publication，FollowPreparedPlans仅测试路径可接受已发布请求；Gateway只向published_snapshot_test_nodes投递，逐连接allow_published也依此。应新增明确的生产节点能力/配置及独立入口，并保留旧模式拒绝证据。J03还需真实指标和结果回报，否则不能判PASS。GoSDK1.27.5已验证官方releases.json的SHA安装在/workspace/scratch/go-sdk/go；/usr/bin/go实际不是Go编译器，不可使用。
