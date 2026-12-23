# D08 J03 M04 正式Secret交付

基线delivery/d08-completion 730add0；main暂为M02 f57e1c1，完整D08后合并。

Secret保留在运维保护的Gateway私有存储，Runner只通过节点证书绑定的ResolveRuntimeSecrets RPC取得当次请求需要的值。服务器重检原command/fencing token/完整计划摘要、当前身份/角色/审批、未过期租约、固定发布和精确引用集合；Provider再按项目/环境/固定版本授权解析。Runner无需增加控制面PG权限或挂载Secret文件。客户端每个请求独立解析，随后仍执行原逐连接授权和固定数字端点检查。

增加capability5和一个RPC，旧14个message、3个enum的原取值、5个RPC定义及包选项不变，proto-compat.json逐项核对。沿用protoc35.1、protoc-gen-go1.36.10、go-grpc1.6.0生成绑定，未升级依赖。Runtime值仅在独立RPC响应、私有进程socket和临时克隆请求中出现；Python渲染只输出固定占位符和引用元信息，不能直接发送占位符。命令、快照、指标、审计不含明文。默认平台placement、Gateway节点和Runner能力都不启用Secret。发布测试路径保留原行为，旧原生/收据入口仍拒绝带Secret的执行。

有限能力上限为64个不同引用、128个敏感头、int64正版本、单值8192 UTF-8字节；控制请求仍16KiB，提交前以真实protobuf ByteSize核验。引用ID保留128字符语义，Unicode不被按字节错误截断。显式auth覆盖继承Authorization时只解析最终有效引用。平台提交先进行受授权的临时解析，缺值/未批准不占新行段或资源；预留事务及运行时继续重新授权。

增量证据：

- rpc-smoke.log 2例通过（4.86s）；rpc-scope.log另外15例通过（22.38s）：证书节点交叉访问、错误命令/fence/digest/ref/version、重复/空引用、角色/身份/审批撤回、移除/错环境/缺文件/过期/未启用均拒绝。默认与缺值不能额外预留1例通过（3.62s）。补固定发布类型守卫后，仅复测授权单例通过。
- 实际pts-runner而非测试工作负载入口：批准的两次回环HTTP都携带正确瞬时值，1例通过（15.71s含fixture重建）；首个响应后移除Secret则第二个请求零流量，未声明能力则零流量，另外2例通过（18.25s）。已完成批次或部分失败均入既有v2队列，检查队列/计划/日志无明文。初次CLI测试有导入错误，修复后只重试失败选择器；保留原失败日志，不计通过。
- Go race验证逐请求取新值、原准备请求不被修改及缺值/重复/错版本/空值/CRLF/超长拒绝：2个顶层加6个子例通过（1.078s）。旧默认发布Secret拒绝和原未发布渲染2个实际PG/Go消费方通过（10.54s）。
- 新5个有限能力/版本/数量/真实线大小/Unicode/有效引用用例，以及既有密封/Secret渲染/私有存储直接消费方，共46 passed（1.44s）。

本切片保留26个新增Python例和Go新增2顶层/6子例的证据，不累加重复执行。Ruff153文件通过。实际CLI测试使用只解析127.0.0.1的测试DNS和自建HTTP服务，无外部HTTP目标；DNS不可用环境明确跳过，不记通过。本机3例均通过。J04仍需完成真正API进程→公开上传/发布→审批CLI→Outbox Worker→Gateway→Runner→遥测→CH→结果的整体闭环和恢复，不能把本次切片当完整D08。
