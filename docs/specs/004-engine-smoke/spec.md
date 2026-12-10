# S004-A：HTTP Mock 与双引擎有限执行

来源：V1.2 §6.1/6.2、§15、§19.8–19.10；FR09/FR13/FR30 的最小可信 POC 子集。运行目标仅为本地新建 HTTP Mock，绝不提供公共任意目标执行入口。

## 循环与验收

| AC | 行为 |
|---|---|
| E01 | Go Mock 只绑定 loopback，按 namespace 记录 received/completed/failed；echo/fail/slow 支持 GET/POST，管理统计不计入业务；请求正文有界、slow 遵守取消 |
| E02 | k6/Locust 能力声明只列已实现的 HTTP、单用户有限迭代和正常停止；TPS、动态 RPS、分布式、其他协议明确拒绝，不把 Locust pacing 当精确 RPS |
| E03 | SmokeSpec 只接受 http://127.0.0.1:<port> 的三个 fixture 路径和显式 namespace；最多 20 请求、100ms 间隔，单用户；不接受秘密/外部目标/重定向/脚本注入 |
| E04 | 编译器生成 k6/Locust 原生脚本，配置使用 JSON literal 编码，脚本禁用重定向并输出计数摘要；只有完整、正确计数与有效退出码才可 COMPLETED |
| E05 | 监督器不用 shell，使用独立 POSIX 进程组，执行总超时和取消均先 TERM、宽限后 KILL，并等待回收；缺摘要、非零退出、计数不全不可误报成功 |
| E06 | 对真实锁定版本进行 echo 成功、HTTP 500 失败、超时、用户停止实验；Mock ground truth 与引擎摘要按同 namespace 比较，保留原始产物与机器可读报告 |

四轮：Go Mock Red/Green；能力/编译/摘要契约 Red/Green；进程监督/取消 Red/Green；真实双引擎 conformance 和回归。失败与取消必须独立于 PASS/FAIL 性能门禁；本轮只说明执行正确性。

## 边界

本地有限请求 fixture 不是正式 Runner/调度/API；不运行未经审批目标。脚本只包含开发夹具配置，不接受真实凭据、公共资产 SecretRef 或任意 native code。Native 进程组用于可信本地 smoke，不声称是脚本安全沙箱。PG/CH、指标 schema v1/直方图、RPS 精度、TPS/动态控制、完整编译器、规模与 Mac M4 整栈尚未验收。版本锁包含已验证的 k6 二进制 SHA256、Locust 依赖锁和 Go 工具版本。
