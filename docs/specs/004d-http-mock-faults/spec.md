# S004-D：HTTP Mock 可配置故障与 ground truth

依据 V1.2 第 19.9 节的 Mock 故障参数与独立 ground truth、15 章 P07 和 20.1 的 L02，补齐 MAC04 的 HTTP 部分。范围是给回环 Go HTTP Mock 增加按 namespace 配置的故障和独立计数，并用真实 k6 在固定到达率下验证平台客户端统计与 Mock 逐项一致。gRPC、Kafka Mock、多 Runner 模拟和正式 Runner 不在范围内；本机数字不是容量承诺。

## 验收契约

| ID | 条件 |
|---|---|
| F01 | `POST /__admin/config?namespace=` 在该 namespace 的第一个业务请求之前冻结故障配置，之后的修改返回 409。未知字段、负数、超过 100 万的间隔、不在 400–599 的错误状态和超过 2000 毫秒的延迟均被拒绝 |
| F02 | 故障按 namespace 内 `/v1/echo` 请求的序号确定：每第 N 个请求返回错误状态、不回应直到客户端放弃，或直接断开连接。限流按 Mock 本地时钟的每秒窗口计算，超出配额的请求返回 429。一个请求命中多种故障时依次按断连、超时、限流、错误取其一；配置的延迟作用于所有被回应的请求 |
| F03 | `/__admin/stats` 给出 received、completed、failed、按状态码统计的应答数 statuses，以及 faults 下的 error、rate_limited、timeout、closed。received 在请求体读完后递增，completed 在处理器结束时递增，不论是否应答；failed 是 400 及以上应答的数量 |
| F04 | `LoadSpec` 接受 `faults` 和 `method`；配置断连故障而方法不是 POST 时在启动引擎前拒绝。k6 脚本对每个请求写一个发起点、一个完成点和一个结果点，结果点的标签是 Mock 应答的状态码，或没有应答时 k6 的错误码 |
| F05 | 采集时结果点按标签汇总，结果点缺失、标签不合法或总数与完成点数量不同则标记 incomplete。判定先以 Mock 的 received、completed、failed 与引擎计数核对，相差超过 0.1% 为 INCONCLUSIVE；随后客户端的状态码分布、超时数和断连数必须与 Mock 的 statuses、faults.timeout 和 faults.closed 逐项相同，否则为 FAIL。配置了延迟时，原始耗时的中位数小于该延迟为 FAIL。dropped 和稳态偏差的规则与 S004-C 相同 |
| F06 | 真实 k6 在本机执行错误状态、限流、超时、断连各一次故障运行和一次 200 毫秒延迟运行，每次 20 秒，五次判定均为 PASS；按序号注入的三种故障，其 Mock 计数等于接收数除以间隔 |

Mock 的计数独立于任何客户端。断连故障要求 POST，是因为 Go 的 HTTP 客户端会在复用的连接被关闭时自动重发一次幂等的 GET 请求，客户端就观测不到这次断连。超时故障不回应请求，处理器只等待客户端放弃；超时在客户端表现为 k6 错误码 1050，断连表现为其他错误码。
