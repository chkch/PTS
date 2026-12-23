# D07 验证记录

基线 e8f8416 的 Foundation 与 ClickHouse 两个 workflow 均 completed/success。当前云目录已重建，重新克隆同一 main；旧目录的未提交证据包没有作为本轮输入。

D07 按身份、持久审批、Secret 三个切片执行增量测试：

- identity.log：身份9例加直接受影响的执行授权及旧CLI，38 passed，3.40s。
- approvals.log：真实 PG 审批跨副本、撤回、分页、项目隔离和错误保持原配置，11 passed，4.17s。
- secrets.log：私有文件边界及真实 PG 计划/环境/固定版本/撤权复检，37 passed，9.89s；其中一个仅检查错误参数类型的用例之后删除，不计产品证据。
- consumers.log：新增项目列表1例、现有成员与准入4例，以及配置/健康/旧CLI39例，44 passed，4.00s。

另以 approval-source.log 单例验证正式 runtime 拒绝空的旧文件审批源，通过。

新增保留47例，均有通过证据；上述执行范围重叠，不累加为不同用例总数。未在每个切片重跑全量。正式 Runner、端到端压测和扩大批次回归留给 D08 相关任务后执行。Ruff 对142个Python文件检查与格式通过；wheel/sdist构建通过。旧Starlette/httpx弃用提示未影响结果，不为此变更依赖。

真实数据库为本任务自行启动的 PostgreSQL17.12容器，绑定127.0.0.1:55437，单容器512MiB/1CPU，随机 schema 每例清理。未接触业务库、真实目标或用户 Secret。测试 fixture 凭据只用于该临时本机容器。原跨主机密度、指定硬件与Scale验收仍未完成。
