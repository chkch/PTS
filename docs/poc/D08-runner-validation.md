# D08 J02 已发布HTTP Runner验证

基线4049858。新增pts-runner生产入口、显式生产发布节点配置及FollowPublishedPreparedPlans；复用原发布能力枚举，RPC字段未改变，旧默认路径保持拒绝。通过服务端PG完整计划和逐连接审批复检、独立固定端点、本地持久claim、Supervisor硬TTL执行有限GET/POST。结果仍pending，J03/J04未完成。

本切片只执行增量和直接消费方：

- CLI配置12项含子例通过（0.029s）：重复/嵌套重复/未知字段、权限、路径、端口、通配、大小、尾随正文及合法精确端点。
- 真实PG/Go/mTLS新增5例有通过证据：两个批准行均执行；首请求撤回审批后第二行零流量；未启用/其他节点零流量；实际生产CLI注册并SIGTERM正常退出。前两例初轮通过，两个负向例修复测试注册等待后仅重试失败选择器，2 passed（9.59s）。CLI初轮行为通过但清理schema死锁，给fixture连接标记唯一application_name并等待本任务会话drain后，仅重试该例，1 passed（5.22s）。保留初轮失败日志，不把它们计为完整通过。
- Go旧发布隔离回归通过；初次遗漏Python变量时收据组按设计跳过，随后仅补该组通过（6.154s），消除该遗漏。
- Python旧发布投递/逐连接授权消费方45 passed（84.05s）。共享PG fixture在未配置PG的默认测试job中明确跳过，2例验证该部署约定；真实PG job仍执行，不以默认job的跳过代替验证。

测试仅向本任务回环HTTP Server发流，使用独立PG schema和临时测试CA。生产执行方法通过真实Go进程验证，测试仅在既有内部DNS钩子返回回环地址，未更改宿主DNS/hosts。生产CLI已验证注册/退出，CLI完整任务到指标结果的测试留在J04。无用户真实目标或Secret。构建三种Runner二进制与Ruff通过。
