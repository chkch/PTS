# 竞品调研与差距对比：nGrinder、阿里云 PTS 与 V1.2 方案

- 调研日期：2026-12-15
- 对比对象：[AI-Performance-Platform-V1.2.md](../../AI-Performance-Platform-V1.2.md)。需求中方案名留空，按仓库当前需求基线处理。
- 方法：只读。nGrinder 读取 GitHub 仓库、Wiki、`messages_en.properties` 和 GitHub API；PTS 读取阿里云官方帮助文档（2.0 与 3.0）。未登录 PTS 控制台，未部署 nGrinder，未改动代码。
- 标注：2026-12-15 第二轮已逐条打开来源核对，第 1 节的事实均有原文对应。更正 2 处：PTS 2.0 的 SLA 通知渠道是邮箱和钉钉机器人，不是只有钉钉；PTS 控制台入口按文档可证实 5 个，不是 6 个。控制台入口和页签名称取自官方文档，未登录控制台核对。核对结果不改变第 5 节的决策。

## 结论

1. 「独立部署、去掉 Grafana/Prometheus/Loki」在设计上已经满足：ADR 07、ADR 12 和第 6 章都写明不部署外部监控，代码只依赖 PostgreSQL 和 ClickHouse 客户端。缺口在验收：FR24 未开始，P25 未运行，仓库没有 `deploy/` 目录。
2. 与两个竞品相比，V1.2 在压测模型、数据分配、指标准确性、门禁和 AI 上领先。真正的缺口有三个：被测端指标、运行期规则与通知、一键安装形态。
3. nGrinder 仓库已于 2025-09-24 归档，最后版本 3.5.9-p1 发布于 2024-06-13，只能作为交互参考，不能作为选型对象。
4. PTS 3.0 暂不支持 SLA 管理、云资源监控和多协议场景，改为性能基线、全链路监控和 JMeter 承接多协议；更丰富的监控依赖可观测监控 Prometheus 版和 ARMS，文档未提及生成式 AI。V1.2 保留原生 WS/gRPC/Kafka 和门禁阈值的路线不需要跟随调整。

## 1. 调研事实

### 1.1 nGrinder

| 项目 | 事实 | 来源 |
|---|---|---|
| 状态 | ✔ 仓库 2025-09-24 归档（只读）；最后版本 3.5.9-p1，2024-06-13；120 个未关闭 Issue；Apache-2.0 | [仓库](https://github.com/naver/ngrinder)、[Releases](https://github.com/naver/ngrinder/releases) |
| 部署 | 单个 WAR：`java -jar ngrinder-controller.war`；默认内嵌 H2，集群模式改用 H2 TCP 或 Cubrid | [Controller Configuration Guide](https://github.com/naver/ngrinder/wiki/Controller-Configuration-Guide) |
| 结构 | Controller（Web）+ Agent（发压）+ Monitor（Agent 的 monitor 模式）。Agent 连接 Controller 的 16001 端口注册；测试期使用 12000 起的端口；Controller 连接被测机的 13243 端口取监控数据 | 同上 |
| 对象 | PerfTest、Script、Agent、User、Tag；脚本存内嵌 SVN 或 GitHub | [PerfTest.java](https://github.com/naver/ngrinder/blob/develop/ngrinder-core/src/main/java/org/ngrinder/model/PerfTest.java) |
| 压测模型 | 只有封闭并发：Agent 数 × 进程数 × 线程数；按时长或按每线程次数运行；进程或线程两级 ramp-up | 同上 |
| 配额 | 每测试最多 10 个 Agent、每 Agent 最多 3000 VU、最多 10 个并发测试、单测试最长 8 小时，均可配置 | Controller Configuration Guide |
| 被测机监控 | Monitor 部署在被测机，采集 CPU 和内存；另可读 `custom.data` 文件，最多 5 个自定义指标 | [Architecture](https://github.com/naver/ngrinder/wiki/Architecture)、[自定义监控](https://github.com/naver/ngrinder/wiki/How-to-add-custom-monitor-data) |
| 脚本 | Jython、Groovy、Groovy Maven；在线编辑器带校验；SecurityManager 限制脚本 | [Test Configuration](https://github.com/naver/ngrinder/wiki/Test-Configuration) |
| 通知 | ✔ 完成后邮件；Webhook 按测试事件触发，带 URL 校验 | `messages_en.properties` 的 `webhook.*` |
| 治理 | 4 种角色；Agent 默认自动审批；分私有 Agent 和共享 Agent | [User Permission](https://github.com/naver/ngrinder/wiki/User-Permission) |
| 缺少 | 无 RPS 模式、无在线调速、无 SLA 规则、无分位数、无报告对比、无 AI | 同上各页 |

### 1.2 阿里云 PTS

| 项目 | PTS 2.0 | PTS 3.0 | 来源 |
|---|---|---|---|
| 形态 | SaaS，施压机由阿里云托管，分公网和 VPC 两种来源 | 同 | [产品概述](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/product-overview/product-overview) |
| 对象 | 压测场景 → 串联链路 → 压测 API；数据文件、数据配置节点、数据导出指令、出参、检查点、SLA、接收人、定时任务 | 3.0 文档中称业务会话 | [场景结构](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/structures-and-data-allocation-in-stress-test-scenarios)、[术语](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/user-guide/terms3) |
| 压力模型 | 并发模式（链路权重 + 起始百分比，可自动递增）；RPS 模式（每个 API 的起始和最大 RPS，只能手动调速）；同一链路后一个 API 的 RPS 不大于前一个 | 模型不变 | [压力模型](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/stress-model) |
| 在线调速 | 运行中可单个链路、整条链路或全场景调速，实时生效；自动递增一经调速即转为手动；有操作记录和笔记 | 新增 `AdjustPtsSceneSpeed` OpenAPI | [调速](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/speed-regulation)、[API](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/developer-reference/api-pts-2020-10-20-adjustptsscenespeed) |
| SLA | 规则覆盖 RT、成功率、RPS，分告警和停止两档，连续 1/3/5 次触发，每 5 秒统计一次；接收人可配置邮箱和钉钉机器人 | 暂不支持，改用性能基线给出通过或失败 | [配置 SLA](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/configure-slas)、[管理接收人](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/manage-recipients)、[版本差异](https://help.aliyun.com/zh/pts/product-overview/differences-and-compatibility-between-versions-2-0-and-3-0) |
| 单机容量口径 | 每个施压 IP 按 500 并发或 4000 RPS 计算，IP 数按最大量向上取整 | 同 | [计费概述](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/product-overview/billing-overview-0) |
| 被测端监控 | 云监控、ARMS、Prometheus 版 | 改为全链路监控（应用、SLB、ECS、RDS） | 版本差异 |
| 报告 | 概览、明细、回溯、SLA 统计、云监控、施压机监控；采样日志默认 1%；同场景最多对比 3 份报告 | 业务监控、施压机监控、采样日志、智能洞察、性能基线对比、全景快照 | [查看报告](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/view-a-stress-test-report)、[PTS 3.0 报告](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/user-guide/check-pts-3-report) |
| 调试 | 单 API 调试和场景调试，展示请求 Timing 瀑布，带出参正则测试 | 同 | [调试场景](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/debugging-scenarios-2) |
| 压力预估 | 无 | 压力预估图：阶梯曲线、总时长公式 | [压力预估图](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/user-guide/pressure-prediction-chart) |
| 导入与录制 | JMX、Postman、HAR、YAML、Swagger；JMeter 原生引擎；浏览器和 Charles 录制 | 新增 Access Log 压测：用网关日志回放流量并自动参数化生成场景 | [功能特性](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/product-overview/pts-features) |
| 协议 | 自研引擎只支持 HTTP/HTTPS；WebSocket、MQTT、gRPC、Kafka、Redis 等是独立的多协议场景类型 | 多协议场景全部移除，改由 JMeter 承接 | 版本差异 |
| AI | 无 | 智能瓶颈分析和调用链分析，依赖 ARMS；没有场景生成或自然语言创建压测 | 版本差异、功能特性 |

### 1.3 前端与交互

入口、页签和页面结构取自官方文档，2026-12-15 第二轮核对；未登录控制台核对实际界面。

| 项目 | nGrinder | 阿里云 PTS 2.0 | 阿里云 PTS 3.0 |
|---|---|---|---|
| 导航 | 性能测试、脚本、帮助；用户、Agent、日志、脚本控制台、系统配置等放在管理下拉菜单 | 性能测试（创建场景、场景列表、报告列表、SLA 管理）、系统管理（接收人管理） | 概览、创建场景、场景列表、报告列表 |
| 建场景 | 写脚本后建测试 | 可视化编排；场景可复制，串联链路可生效和失效，API 可复制 | 可视化编排；概览页提供一分钟快速压测，只填 RPS 和时长 |
| 场景编辑 | 测试配置页选 Agent 数、每 Agent 的 VU 数、时长或次数、Ramp-up | 页签为场景配置、施压配置、SLA 定义、高级设置、云资源监控 | 场景配置页签；API 节点内分请求参数、Header、Body、出参、检查点、前置节点、后置节点 |
| 调试 | 脚本编辑器的校验按钮 | 单 API 调试和场景调试；Timing 瀑布分 DNS Lookup、Get Connected、Request Sent、Waiting、Content Download 五段；出参正则测试器 | 采样日志中的 Timing 瀑布为同样五段 |
| 运行中 | TPS、MTTFB、累计统计、Agent 状态、目标主机状态；测试进入准备状态后不能再修改配置 | 单个调速、批量调速；操作记录和笔记 | 场景调速 OpenAPI（`AdjustPtsSceneSpeed`） |
| 报告 | TPS、平均耗时、MTTFB、错误数、目标主机监控；导出图片和 CSV | 概览、明细（SLA 统计、云监控详情、施压机监控）、回溯；最多对比 3 份 | 全局监控（业务监控、施压机监控）、请求采样日志、智能洞察、性能基线对比、全景快照；最多对比 3 份 |
| 结论 | 无 | SLA 统计 | 性能基线按指标显示成功或失败 |

来源：nGrinder 的 `messages_en.properties` 和 [Test Configuration](https://github.com/naver/ngrinder/wiki/Test-Configuration)；PTS 2.0 的[创建场景](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/create-a-stress-testing-scenario-6)、[调速](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/speed-regulation)、[调试场景](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/debugging-scenarios-2)、[查看报告](https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/view-a-stress-test-report)；PTS 3.0 的[创建场景](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/user-guide/create-a-stress-test-scenario)、[一分钟发起压测](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/getting-started/how-to-initiate-a-stress-test-in-one-minute)、[查看报告](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/user-guide/check-pts-3-report)、[调速 API](https://help.aliyun.com/zh/pts/performance-test-pts-3-0/developer-reference/api-pts-2020-10-20-adjustptsscenespeed)。

## 2. 与 V1.2 的差异

| 维度 | nGrinder | 阿里云 PTS | V1.2 现状 | 判断 |
|---|---|---|---|---|
| 部署与依赖 | 单 WAR 加内嵌 H2 | SaaS | Compose；PostgreSQL、ClickHouse、k6、Locust；多进程 | 独立，但比 nGrinder 重，缺一键形态（G8） |
| 压测模型 | 封闭并发；时长或次数 | 并发和 RPS；并发可自动阶梯 | VU、RPS、TPS；固定、阶梯、突发、长稳、预热；WS 三维控制 | 领先 |
| 在线调速 | 无 | 全场景、链路、API 三级实时调速 | 暂停、恢复、停止、VU 调整为 P0；RPS 在线调压为 P1（ADR 23） | 已知取舍，受 k6 限制 |
| 场景编排 | 只能写脚本 | 串联链路加指令节点 | 结构化树：串行、并行、漏斗、混合；另可写原生脚本 | 领先 |
| 数据驱动 | 文件分发到 Agent，安全分发 | CSV 多文件、基准列、只轮询一次 | 版本化、行段唯一分配、账户租约、文件关联、耗尽策略 | 领先 |
| 断言与成功率 | 脚本内断言 | 检查点；区分请求成功率和业务成功率 | 提取、断言、事务（FR06）；业务成功率进入门禁 | 持平 |
| 运行期规则与通知 | 邮件、Webhook；无 SLA | SLA 规则、告警或停止、接收人、邮箱和钉钉机器人 | 事后门禁阈值和安全上限；没有运行期规则，没有通知渠道 | 缺口 G2 |
| 被测端监控 | CPU、内存加 5 个自定义指标 | 云监控或全链路监控 | 不采集（ADR 07）；报告给只读外链（ADR 27） | 缺口 G1 |
| 调试 | 脚本校验后单 VU 运行 | Timing 瀑布、出参测试器 | 单步、整链、Smoke，脱敏请求、响应和变量 | 缺口 G3 |
| 报告 | TPS、MTT、MTTFB 曲线；无分位数 | 概览、明细、回溯、采样日志、对比 | 实时报告、逐级钻取、对数桶分位区间、SLO 阈值精确计数、可信度 | 领先 |
| 基线与结论 | 无 | 3.0 用性能基线给出通过或失败 | 基线、版本对比、CI 门禁三态（FR19） | 领先 |
| 脚本与引擎 | Jython、Groovy | 自研引擎加 JMeter | k6 和 Locust；DSL 只编译到 k6 | 不含 JMeter，有意不采纳 |
| 协议 | HTTP | 2.0 有多协议场景；3.0 移除 | HTTP、WS 为 P0；gRPC、Kafka 为 P1 | 领先，但未实测（P08–P13 未运行） |
| 导入与录制 | 无 | JMX、Postman、HAR、Swagger、Access Log | OpenAPI、Postman、Proto（FR25，P1）；流量录制为 P2 | 缺口 G6 |
| 施压机管理 | 从 Controller 下载即用；自动审批；区域分组 | 托管，可运行中扩容 | mTLS 注册、租约、资源池、标签、审批、排空 | 更严格；安装体验未定义（G5） |
| 权限与配额 | 4 种角色；全局配额 | RAM | 项目 RBAC、服务账号、审计、配额（FR01） | 领先 |
| 定时任务 | 单次定时 | 日、周、crontab | FR26，P1 | 持平 |
| AI | 无 | 智能瓶颈分析，依赖 ARMS | 场景生成、调试、诊断、Agent 运行时（FR20–FR23） | 领先；诊断质量受 G1 制约 |
| 前端与交互 | 服务端渲染，jQuery 和 jqPlot | 场景为中心；文档可见入口为创建场景、场景列表、报告列表、SLA 管理、接收人管理 | 规划 6 个一级模块、约 20 个子页面，资产优先；Vue 尚未开工 | 可调整（G7） |

### 2.1 缺口

| 编号 | 缺口 | 影响 |
|---|---|---|
| G1 | 没有被测端指标，只给外部监控系统的只读外链 | 容量测试分不清施压机饱和还是被测系统饱和；没有外部监控时报告不完整；AI 诊断缺少服务端证据 |
| G2 | 没有运行期规则和通知渠道 | 长稳测试中成功率或 RT 恶化不能自动告警或停止；测试结束无人知晓 |
| G3 | 调试页没有请求耗时拆解和出参测试器 | 排查慢请求和编写提取规则要多试几轮 |
| G4 | 负载配置未写明换算提示 | 用户不清楚目标 RPS 对应多少 VU、需要几台 Runner |
| G5 | Runner 安装步骤未定义 | 新增施压机依赖手工配置证书 |
| G6 | 导入范围不含 HAR 和访问日志 | 从浏览器或网关日志建立场景的路径不通 |
| G7 | 基础版信息架构按资产拆页 | 跑通一条链路要跨多个页面 |
| G8 | 独立部署没有验收证据 | 「可独立部署」目前只是设计声明 |

### 2.2 有意不采纳

- JMeter 引擎：引入第三引擎，与 ADR「不建设第三引擎」冲突。
- 调用链、APM 和全链路影子库：与 ADR 07 冲突，建设成本高。
- 云施压源、流量地域分布和按 VUM 计费：私有化部署不适用。
- Jython、Groovy 脚本，内嵌 SVN，SSH 部署监控：技术栈老旧，安全模型不如 mTLS 通道。
- PTS 3.0 移除多协议和 SLA 的做法：V1.2 的 WS、gRPC、Kafka 原生支持和门禁阈值是既定目标。

## 3. 需求评估

| 需求 | 有效性 | 可行性 | 现状 | 结论 |
|---|---|---|---|---|
| 作为独立平台，可独立部署 | 高：内网压测，数据不出域 | 高：ADR 01、09、12、14 已按 Compose 设计 | FR24 未开始，P25 未运行，没有 `deploy/` | 有效；需要提前验收，并收敛 Lite 的组件数 |
| 所有功能完整使用 | 高，但需要定义边界 | 高 | AI 能力依赖模型；传统功能不依赖模型 | 「无 AI 时传统功能全部可用」应作为完整性的一部分；G1、G2 不补则报告和值守不完整 |
| 减少不必要的外部依赖 | 高 | 高 | 代码依赖只有 PostgreSQL 和 ClickHouse 客户端；没有 Grafana、Prometheus、Loki 引用 | 对点名的三个组件已经满足；还能收窄的只有 Locust 的交付阶段和 ClickHouse 的适用范围 |

当前运行时依赖共 5 项：容器运行时、PostgreSQL、ClickHouse、k6、Locust（按需 Profile）。建议把这份清单写成封闭集合，新增依赖必须单独立 ADR。

## 4. 建议采纳项

| 编号 | 建议 | 来源 | 优先级 | 成本 |
|---|---|---|---|---|
| A1 | 被测端主机指标：Runner 增加 probe 模式，只采集 CPU、内存、网络、磁盘、TCP 重传，经现有 mTLS 遥测通道入库，与客户端指标同时间轴展示 | nGrinder Monitor | P0 | 低到中：遥测上传可复用；Runner 当前只依赖 grpc 和 protobuf，没有主机采集代码，需引入 gopsutil |
| A2 | 运行期规则：成功率、RT、错误率触发告警或停止，连续 N 个窗口生效；通知走 Webhook（飞书）和可选邮件 | PTS SLA，nGrinder Webhook | P0 | 低，复用 1 秒指标和命令通道 |
| A3 | 调试页增加请求 Timing 瀑布和出参提取测试器 | PTS 调试页 | P0 | 低，k6 已输出分段耗时 |
| A4 | 负载配置页显示压力预估：目标 RPS × 实测 RT 得到建议 VU，按单 Runner 认证容量得到所需 Runner 数，阶梯模式给出总时长 | PTS 3.0 压力预估图、单 IP 容量口径 | P0 | 低，`estimate_resources` 已有 |
| A5 | Runner 一行安装：一次性令牌引导脚本自动取证书并注册 | nGrinder Agent 下载 | P0 | 低 |
| A6 | 基础版导航以场景为中心，API、参数文件、公共配置在场景编辑器内联创建；报告页签命名对齐 PTS 3.0 | PTS 控制台结构 | P0 | 中，Vue 尚未开工，现在调整不影响已有页面 |
| A7 | FR25 导入范围增加 HAR | PTS 导入 | P1 | 低 |
| A8 | Lite 部署收敛为 3 个容器：平台单进程、PostgreSQL、ClickHouse；每个里程碑在全新机器重跑「安装 → 快速压测 → 报告」 | nGrinder 单包启动 | P0 | 中，需定义单进程角色 |
| A9 | 基础版只交付 k6，Locust 原生脚本顺延到完整版 | 减少依赖 | 已采纳，Locust 为 P1 | 负成本 |
| A10 | 访问日志生成场景草稿：从网关访问日志推导接口比例和参数 | PTS 3.0 Access Log 压测 | P2 | 高 |

## 5. 决策（2026-12-15 已确认）

| 编号 | 决策 | 确认结果 | 落地位置 |
|---|---|---|---|
| D1 | 被测端指标 | 主机 probe：Runner 以 probe 模式采集 CPU、内存、网络、磁盘、TCP 重传，不部署 Prometheus | ADR 28；FR33；P29 |
| D2 | 运行期规则与通知 | 规则加通知：按成功率、平均 RT、错误率触发告警或停止，Webhook（飞书）通知，邮件可选 | ADR 29；FR34；P29 |
| D3 | 基础版引擎 | 基础版只交付 k6，Locust 原生脚本顺延到完整版 | ADR 30；FR09 |
| D4 | Lite 部署形态 | 3 个容器：平台单进程、PostgreSQL、ClickHouse；所有 Profile 同一遥测后端；每个里程碑重跑安装验收 | ADR 31；FR24；P25 |
| D5 | 前端交互采纳项 | A3、A4、A5、A6、A7 全部采纳，A7 保持 P1 | ADR 32；FR07、FR10、FR12、FR25 |
| D6 | 落地方式 | 写入基线，同步实施计划与追踪矩阵 | 基线第 21 章第二节；docs/plans |
