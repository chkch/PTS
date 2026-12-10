# S002 循环验证记录

来源：V1.2 §4.1–4.2、§5、§12；本轮延续 S001 的功能分支。环境：Linux x86_64、Python 3.12.14、uv 0.13.9。只请求测试进程自己创建的 loopback 夹具，没有外部目标或负载测试。

| 循环 | 首次 Red（实测） | Green（实测） | 交付 |
|---|---|---|---|
| 1 配置/版本/快照 | 17 failed / 101 passed；resolve_http 尚未实现 | 118 passed | 固定层级、Header 大小写/删除、明确版本与项目隔离、不可变快照 |
| 2 变量/URL/JSON | 20 failed / 118 passed；prepare_request 尚未实现 | 138 passed | 类型保持、JSON 安全渲染、缺失变量拒绝、路径/query 编码、渲染后 Header 校验 |
| 3 密钥/签名 | 15 failed / 138 passed；缺少 runtime resolver/signer 接口 | 153 passed | 项目+版本 SecretRef 注入、Bearer/no-auth、仅本次准备缓存、最终请求签名、错误脱敏 |
| 4 复查边界 | 10 failed / 156 passed；发现 URL 和可重建快照边界缺口 | 166 passed | 拒绝空 query/fragment、动态 origin、非法百分号；快照必须包含完整 resolved config |

每轮失败均来自新增验收行为，不以依赖安装失败冒充 Red。循环 1 与 2 已分别形成独立提交；循环 3/4 在回归通过后形成后续提交。新增本地 HTTP 集成回归后，`make check` 实测 **167 passed**，Ruff 静态与格式检查通过。`uv build` 成功，隔离安装构建 wheel 后再运行全部用例：**167 passed**。

## 本地 HTTP 契约

测试 `tests/integration/test_http_wire_contract.py` 真实执行：配置继承 → 冻结并保存 snapshot.json → 验证恢复 → 动态变量和类型化 JSON → 运行时 SecretRef → fixture-specific HMAC 签名 → 向临时 loopback HTTP 服务发送一条 POST。服务端验证实际 path/query/body、Bearer、签名、被删除 Header 及覆盖来源；结束关闭 socket 和线程。持久化快照和运行时 repr 均不含解析后的 token。

这是 test-only transport，签名算法是夹具明确规定的协议，未作为通用 HMAC 产品能力。没有生产请求执行入口，也不表示白名单/RBAC/网络隔离已经实现。错误码不回显 SecretResolver/Signer 异常正文；密钥管理及授权由后续领域服务提供，当前强制通过明确的运行时接口。

## 验收边界

H01–H08 对应的当前子集行为已验证。FR03/FR08 仍为 IN_PROGRESS；OAuth 刷新、hooks、完整资产发布/API、非 JSON body、实际引擎编译和安全审批尚未交付。P03 的领域/HTTP 契约证据已具备，但环境级 POC 仍 NOT_RUN；所有 P01–28 / MAC01–10 不因本轮测试而自动通过。Go Runner、PG/CH、k6/Locust、Mac M4 整栈和 Linux Scale 仍待执行。
