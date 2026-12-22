# AI Native 性能压测平台 V1.2

**正式 PRD、详细技术设计、前端交互、数据库/API、独立部署及 POC 实施方案**

- 日期：2026-12-15；状态：已确认需求基线（V1.2 修订确认；原基线提交 `a55fee5`，变更清单见第 21 章；第二轮修订依据竞品对比与独立部署确认，见第 21 章第二节）。
- 修订依据：[V1.2 方案合理性评审](docs/reviews/V1.2-solution-review_2026-12-15.md) 与[竞品调研与差距对比](docs/reviews/competitor-benchmark_2026-12-15.md)，逐条对应关系见第 21 章。
- 依据：V1.0 已保存方案、V1.1 正式方案、竞品评审及 V1.2 八项工程确认；最新补充要求优先。
- 本文完整继承 V1.1 产品基线，新增 Mac 本地研发与跨平台工程规范，不覆盖 V1.0/V1.1。所有性能数字、工期及未明确确认的技术实现均为建议，待 POC 实测。

## 1. 决策记录与范围

| ADR | 最终决策 | 状态 |
|---|---|---|
| 01 | 独立私有化平台；PTS 为产品体验首要参考，nGrinder 为执行节点管理参考 | 确认 |
| 02 | k6 + Locust；HTTP/HTTPS 优先，WS/gRPC/Kafka 保留 | 确认 |
| 03 | K8s/VM/物理机混合资源池；100,000 有效 WS 连接 | 确认 |
| 04 | FastAPI 模块化控制面 + 独立执行面；Go Runner | 路线确认，技术栈建议 |
| 05 | 快速、结构化可视化、原生脚本、AI 四入口 | 确认 |
| 06 | ClickHouse 统一存平台指标及日志；PostgreSQL 存业务元数据 | 确认 |
| 07 | 只监控平台 API、调度、Runner、引擎和客户端测试结果；取消 SUT 应用内部 Monitor、Trace（含接收、存储、展示）；主机级指标例外见 ADR 28 | 由 ADR 28 修订 |
| 08 | PostgreSQL 任务队列、本地文件优先；Redis/MQ/S3 非强制 | 确认 |
| 09 | Lite/Standard/Enterprise 同代码独立部署 | 确认 |
| 10 | AI 工作台、Copilot、自动工作流；云/本地 LLM；无 AI 可运行 | 确认 |
| 11 | Agent Runtime、MCP Client、Skills 管理；可选 MCP Server 默认关闭 | 确认 |
| 12 | CI/CD 触发与版本性能基线；外部系统非运行依赖 | 最新要求覆盖旧选项 |
| 13 | POC→基础版→完整产品版 | 确认 |
| 14 | Mac M4 16GB 首要研发；原生应用 + Docker 基础设施 | 确认 |
| 15 | Runner Native/Container/Kubernetes；Linux ARM64/AMD64 | 确认 |
| 16 | 云端 LLM 优先，本地模型及第三方 Runtime 按需 | 确认 |
| 17 | PG/CH 轻量配置、TTL、资源和宿主配额 | 确认 |
| 18 | 四协议 Mock、多 Runner 模拟、Makefile/Compose Profiles | 确认 |
| 19 | Mac Local POC + Linux Scale POC，正式基线隔离 | 确认 |
| 20 | 基础版 P0 收缩：AI 调试闭环、K8s 执行、gRPC/Kafka Mock、Helm/离线包、Locust DSL 编译移入 P1 | 确认 |
| 21 | 10 万有效 WS 连接保留为 W3–4 Go/No-Go 与 Scale 认证门槛，不阻塞基础版发布 | 确认 |
| 22 | 结构化 DSL 只编译到 k6；Locust 仅运行原生脚本 | 确认 |
| 23 | 在线控制分级：暂停/恢复/停止与 VU 数调整为 P0；RPS/TPS 在线任意调整为 P1，须经 POC | 确认 |
| 24 | 延迟直方图 schema v2：相对宽度 ≤5% 的对数桶（边界向上取整到微秒，宽度允许再加至多 1 微秒），另按冻结的 SLO 阈值精确计数；门禁跨限判 INCONCLUSIVE | 确认 |
| 25 | K8s 执行模式（P1）只允许 Runner Pod 形态，由本地租约终止引擎，不使用 Operator TestRun 直接发流 | 确认 |
| 26 | 第三方 Agent Runtime 最多 1 个进入 P1 POC，其余 P2/待确认 | 确认 |
| 27 | 报告可生成指向现有监控系统的只读外链；平台不代理、不存储外部监控系统的数据，不提供 SUT 应用内部指标查询；主机级指标由 ADR 28 的 probe 采集 | 由 ADR 28 修订 |
| 28 | 被测端主机指标：Runner 以 probe 模式可选部署在被测主机，只采集 CPU、内存、网络、磁盘、TCP 重传，经现有 mTLS 遥测通道写入 perf_gauge；不采集应用内部指标，不部署 Prometheus | 确认 |
| 29 | 运行期规则与通知：成功率、平均 RT、错误率规则按连续 N 个窗口触发告警或停止；完成、失败、告警经 Webhook（飞书）通知，邮件可选；规则由控制面确定性执行，不经 AI | 确认 |
| 30 | 基础版只交付 k6；Locust 原生脚本及其指标 SDK、镜像顺延到完整版（P1）。ADR 02 的双引擎目标不变，只调整交付阶段 | 确认 |
| 31 | Lite 部署固定为 3 个容器：平台单进程（API、Scheduler、Gateway、Ingest、Web）、PostgreSQL、ClickHouse；所有 Profile 使用同一遥测后端；运行时依赖为封闭集合，新增依赖须单独立 ADR；每个里程碑在全新机器重跑安装到报告的验收 | 确认 |
| 32 | 前端交互采纳：调试页增加请求 Timing 瀑布与出参提取测试器；负载配置页显示压力预估；Runner 一行安装；基础版导航以场景为中心；FR25 导入范围增加 HAR | 确认 |

不建设：SUT 应用内部监控（JVM、数据库、中间件指标）、SUT 日志采集、Trace/APM、外部知识库强制依赖、通用 DAG 编辑器、任意代码逆向可视化、自研数据库、计费、多引擎以外的第三引擎（除非 POC 失败后重新评审）。被测主机级指标只通过 ADR 28 的 probe 采集。允许针对被测 API 采集客户端响应、错误及协议事件，不等同于采集被测服务内部日志。

## 2. PRD：目标、用户和场景

目标：让测试、研发、测试负责人和流水线在同一平台完成接口基准、容量、混合业务、阶梯、突发、长稳、性能回归；AI 降低设计、脚本、执行和分析成本。平台安全控制不依赖 LLM。

| 角色 | 工作任务 | 核心入口 |
|---|---|---|
| 功能测试 | 单接口、链式登录业务、参数化、调试 | 快速/可视化 |
| 性能工程师 | 多业务流量、独立调速、长连接、复杂 SDK | 可视化/原生 |
| 研发 | 分支/版本性能回归、接口容量 | 快速/CI |
| 负责人 | 门禁、风险、基线审核 | 报告/基线 |
| 管理员 | 权限、资源池、模型和插件治理 | 设置 |
| Agent | 生成、调试、执行建议、分析 | 内部工具 |
| CI 服务账号 | 固定计划执行与结果查询 | API/CLI |

真实场景：单个查询 API 的 RPS 基准；登录→下单→查询→撤单链路；多个独立 API 混合流量；浏览→详情→下单→支付漏斗；交易 API HTTP 请求与 WS 推送关联；Kafka 生产/消费及 gRPC；固定负载比较版本；AI 自动生成方案并审批执行。WS 20s 心跳、连接目标和消息速率独立控制。

### 2.1 功能需求矩阵

P0=基础版；P1=完整 V1.2；P2=后续可选，不影响确认的总体协议和 AI 范围。

| ID | 需求 | 优先级 | 验收行为 |
|---|---|---|---|
| FR01 | 项目、成员、角色、环境、白名单 | P0 | 项目隔离；无权不可执行 |
| FR02 | API 库、URL/cURL 快速创建 | P0 | 输入请求即可调试并保存/运行 |
| FR03 | 公共 Header/Auth/Timeout/脚本配置 | P0 | 多接口复用并可覆盖、版本锁定 |
| FR04 | CSV/JSONL 参数文件、数据集、账户池 | P0 | 预览、列映射、唯一分配、耗尽策略 |
| FR05 | 结构化串行、并行、独立链路、漏斗 | P0 | 顺序、权重及变量可验证 |
| FR06 | 参数提取、动态函数、断言、事务 | P0 | 登录 token 及订单 ID 传递 |
| FR07 | 调试单步、整链、脚本 Smoke | P0 | 显示脱敏请求/响应及变量；每个请求展示 DNS、TCP、TLS、TTFB、下载分段耗时；出参提取规则可在最近一次响应上试跑 |
| FR08 | 脚本/场景/计划版本、复制、回滚 | P0 | 执行快照可复现 |
| FR09 | k6 编辑、上传、校验；结构化 DSL 仅编译到 k6；Locust 原生脚本为 P1 | P0/P1 | 基础版 k6 可运行原生脚本，DSL 编译产物只有 k6；Locust 原生脚本在完整版交付；能力不支持则拒绝 |
| FR10 | VU/RPS/TPS、固定/阶梯/突发/长稳 | P0 | 曲线预览和实测差异；压力预估显示目标 RPS 与实测 RT 换算的建议 VU、按 Runner 认证容量计算的所需节点数、阶梯模式总时长 |
| FR11 | 在线暂停/恢复/停止与 VU 数调整；全局/链路 RPS/TPS 在线调压 | P0/P1 | 暂停/恢复/停止/VU 调整为 P0；到达率在线任意调整为 P1，须经 P07/P10 POC；revision/ACK、能力约束 |
| FR12 | Runner 注册、资源池、租约、调度 | P0 | VM/K8s 混合执行；一次性令牌引导脚本完成取证书、注册和能力上报 |
| FR13 | HTTP/HTTPS，HTTP2 依能力 | P0 | 请求、业务断言、连接复用 |
| FR14 | WS/WSS 长连接、心跳、消息控制 | P0 | WS 功能与单机密度为 P0；10 万连接为 Scale 认证门槛（P09/P11），不阻塞基础版发布 |
| FR15 | gRPC Unary/Streaming | P1 | 真实协议测试，复杂模式用原生脚本 |
| FR16 | Kafka Producer/Consumer | P1 | 消息速率、关联及超时 |
| FR17 | ClickHouse 指标、错误采样、平台日志 | P0 | 无外部监控可查询 |
| FR18 | 实时报告、逐级钻取、历史报告 | P0 | 场景→链路→API→样本 |
| FR19 | 基线、版本对比、CI/CD 门禁 | P0 | 发布版本绑定，机器可读结果 |
| FR20 | AI 模型管理、场景/脚本生成及调试 | P0/P1 | 模型网关与草稿生成为 P0；AI 调试与自动修复闭环为 P1；云/本地切换，禁用 AI 可用 |
| FR21 | Agent Runtime、Skills、MCP Client 管理 | P1 | 安装/配置/权限/健康/审计 |
| FR22 | AI 执行、诊断、报告、自适应策略 | P1 | 证据化、审批、确定性停压 |
| FR23 | 可选 MCP Server | P1 | 默认关闭、项目级授权 |
| FR24 | Compose、Helm、离线包、备份升级 | P0/P1 | Compose 单机部署与备份为 P0：Lite 为平台单进程、PostgreSQL、ClickHouse 3 个容器，全新机器按安装文档完成安装、快速压测和报告，全程不访问外部监控、模型和 CI；Helm、离线包为 P1 |
| FR25 | OpenAPI/Postman/HAR/Proto/Schema 导入 | P1 | 预览冲突、敏感字段脱敏 |
| FR26 | 定时测试、模板库、报告导出 | P1 | 任务与基线追溯 |
| FR27 | 流量录制、复杂自由 DAG | P2 | 不纳入 V1.2 必须交付 |
| FR28 | Mac ARM64 混合开发、轻量 Profile | P0 | MAC01–02 |
| FR29 | Native/Container/K8s 执行适配与双架构 | P0/P1 | Native/Container 与双架构为 P0（MAC03、08）；K8s 执行为 P1 |
| FR30 | 四协议 Mock、多 Runner 模拟 | P0/P1 | HTTP、WS Mock 与多 Runner 模拟为 P0；gRPC、Kafka Mock 随 F01；MAC04 |
| FR31 | 资源保护、Makefile、开发数据生命周期 | P0 | MAC06–07 |
| FR32 | Local/Scale POC 与基线隔离 | P0 | MAC09–10 |
| FR33 | 被测端主机指标（Runner probe 模式） | P0 | probe 只采集主机级指标并经 mTLS 遥测通道入库；报告与客户端指标同时间轴展示；未部署 probe 时报告标注缺失，不影响执行 |
| FR34 | 运行期规则与通知 | P0 | 规则按成功率、平均 RT、错误率及连续窗口数触发告警或停止；停止走与手动停止相同的停流路径；完成、失败、告警的发送结果可查询 |

## 3. 竞品采纳策略与产品信息架构

PTS 官方文档提供全局/业务会话参数、文件参数及多文件基准读取、VU/RPS 负载、API 级调速；采用其链路分组和低门槛配置理念，而非复制云资源依赖。nGrinder 参考 Controller/Agent、快速发压、节点管理，不复用其引擎。产品无外部监控界面依赖。

一级导航：工作台（四入口、近期任务、AI）；测试中心（API、公共配置、参数文件、脚本、场景、计划）；执行中心（运行、历史、定时）；监控与报告（平台健康、任务报告、版本基线）；AI 中心（会话、模型、Agent、Skills、MCP、工作流）；资源与设置（Runner、资源池、环境、权限、审计）。全局项目切换及 Copilot。

基础版按场景为中心组织导航（ADR 32）：工作台、场景（列表、编排、调试）、执行与报告（运行、历史、报告、基线）、资源（Runner、资源池）、设置（环境、成员、通知渠道）。API、公共配置、参数文件在场景编辑器内以抽屉内联创建和引用，独立管理页随资产规模启用。AI 中心只显示已交付的模型和草稿生成入口。报告页签依次为概览、业务监控、施压机监控、被测端主机、采样日志、基线对比；未部署 probe 时不显示被测端主机页签。

### 3.1 页面交互详细规格

| 页面 | 主要区域 | 交互及边界 |
|---|---|---|
| 工作台 | 快速 URL/cURL、最近场景、任务状态 | 直接调试→配置负载→预检→启动；自动创建执行快照，可另存 |
| API 编辑器 | 左 API 列表，中请求，右响应/断言 | Params/Headers/Auth/Body/Timeout/提取/脚本；显示继承来源和覆盖差异 |
| 公共配置 | 配置组、版本、引用关系 | 批量复用，修改只影响草稿；发布后固定版本 |
| 参数文件 | 上传、预览、列映射、使用规则 | 显示数据行数、唯一键、分片预估、耗尽风险 |
| 场景编辑器 | 左链路树，中步骤，右节点配置 | 多链路、串行、有限并行、条件、漏斗；可排序、复制、折叠 |
| 负载配置 | 模式、曲线、链路配额、资源、压力预估 | 自动计算 API 预期 RPS；压力预估按目标 RPS 与调试实测 RT 给出建议 VU，按 Runner 认证容量给出所需节点数，阶梯模式给出总时长；不可支持模式禁用并解释 |
| 调试页 | 步骤结果、输入/输出变量、耗时、Timing 瀑布、出参测试器 | 仅小样本真实请求；鉴权/正文脱敏；有副作用需确认；每个请求显示 DNS、TCP、TLS、TTFB、下载分段；提取规则可在最近一次响应上试跑并显示命中值（脱敏） |
| 执行详情 | KPI、性能图、链路明细、调压栏、规则事件 | 全局/链路/API 独立配额仅在能力允许时显示；操作时间标记；规则告警和停止事件按时间标记显示，与手动操作并列 |
| 错误详情 | 错误码、失败原因、采样请求 | 按时间/接口/Worker 检索；不显示服务端内部日志 |
| 报告 | 概览、业务监控、施压机监控、被测端主机、采样日志、基线对比、AI | 统一时间轴、钻取、导出、可信度、版本对比；被测端主机页签叠加 CPU、内存、网络、磁盘、TCP 重传，未部署 probe 时整页标注指标缺失 |
| 基线页 | 版本、负载指纹、阈值、趋势 | 审核晋升、回滚、不可比原因 |
| Agent 中心 | 模型/Runtime/Skill/MCP 列表 | 安装预览、版本锁定、权限审批、健康检查、日志、停用 |
| 资源页 | 节点列表、标签、角色、CPU/RSS、版本 | 注册令牌、隔离、排空、升级与回滚；节点角色区分施压和 probe；生成一行安装命令，内含一次性令牌，脚本自动取证书并注册 |

场景编辑示意：

```text
交易业务场景 [草稿 v3] [调试] [保存] [发布] [执行]
场景编排 | 参数配置 | 施压配置 | 安全阈值
链路 A 登录→下单→查询→撤单      [事务 TPS: 700]
  登录 POST /login              [公共鉴权: none]
  下单 POST /orders             [提取 orderId]
  查询 GET /orders/${orderId}    [断言 state]
  撤单 POST /cancel             [业务断言]
链路 B 行情查询                 [独立 RPS: 3000]
链路 C WS 订阅                  [连接 100000]
右侧: 当前节点请求 / 公共配置继承 / 参数 / 断言 / 超时 / 脚本
```

快速配置不强制先创建计划；可视化 DSL 单向编译到原生脚本；编译结果可下载或另存原生模式，禁止假装任意脚本可逆向无损编辑。所有入口共享 Run 和报告模型。

## 4. HTTP API 与公共资产设计（核心）

### 4.1 API 对象与公共配置

API 定义：method、base URL 引用、path、query、headers、cookies、body 类型(JSON/form/multipart/raw)、auth、connect/request timeout、redirect、TLS 验证、HTTP version、连接复用、重试、前置/后置脚本、提取、断言。默认 TLS 验证开启，非幂等请求默认不自动重试。

公共配置对象：环境 base URL、Header Set、Auth Profile（Bearer、Basic、API Key、OAuth token、HMAC 签名、无鉴权）、Timeout Profile、TLS Profile、Request Hook Bundle、响应断言模板。Header 名大小写不敏感；禁用项通过 tombstone 明确删除继承值；敏感 Header 使用 SecretRef。脚本依语言/引擎兼容性声明，不自动翻译 Python 与 JS。

优先级：平台默认 < 项目公共配置 < 环境 < 场景 < 链路 < API 步骤 < 获批执行覆盖；安全限制独立，不能被覆盖。变量作用域独立于配置层级，显式命名空间避免冲突。所有引用在发布/执行时解析为不可变版本，运行只注入授权 Secret，保存脱敏快照及 digest。签名应在最终 URL、body、headers 渲染之后执行，避免签名失效。公共鉴权可在链路 Setup 调用一次并缓存至 VU/session，也可每次刷新；并发刷新需 single-flight，过期策略可配置。

### 4.2 参数化和文件管理

| 类型 | 作用域 | 例子 |
|---|---|---|
| 常量/环境变量 | 项目/场景 | base URL、symbol |
| 动态函数 | 每请求/事务/VU | uuid、timestamp、randomInt |
| 参数文件 | 每行/事务/VU/请求 | account、symbol、price |
| 出参 | 链路事务或 VU | token、orderId |
| Secret | 授权运行时 | API key、签名 secret |

`${env.base_url}`、`${data.account}`、`${session.token}`、`${txn.order_id}`、`${fn.uuid()}` 为建议语法，类型保持；JSON 值不使用未经转义的字符串拼接。未定义变量默认校验失败，缺失出参按失败策略终止链路；不得默认空串。并行分支各自变量空间，合并使用显式映射，禁止竞态覆盖。跨链路共享只允许显式受控关联存储。

参数文件支持 CSV UTF-8/BOM、JSONL，上传校验列名、类型、空值、行宽、大小；文件不可变版本与 SHA256；预览限制行数并脱敏。支持顺序、随机（可设种子）、循环、唯一不重复、按 VU 固定、按事务/请求读取。多文件关系支持基准文件按行对齐（长度不等须显式循环/拒绝），以及按键 join（重复键/缺失键策略）；默认不做隐式笛卡尔积。

分布式唯一数据分配：预先按 shard 切分全局行号范围，或批量申请行段；每次请求只在本地取行。禁止 Worker 自行从 0 重复读取。按 VU 固定账号时使用 account lease，失败后先隔离再释放；不可直接将未完成交易账号分给其他 Worker。耗尽策略 stop-chain/stop-run/recycle（只适合允许重复数据）。可预估需求=到达率×时长×每事务读取数，另加预热和安全余量。调试使用独立样本，不消耗正式配额。

### 4.3 场景与流量模型

| 模型 | 定义 | 约束 |
|---|---|---|
| 单 API | 一个步骤反复执行 | RPS 或 VU |
| 多 API 独立并发 | 各 API/链路各自调度 | 可分配 API RPS |
| 串联业务链 | 上一步完成后进入下一步 | 以事务 TPS/VU 为主 |
| 有限并行 | 同事务 fan-out + join | all/any、最大并行、失败策略 |
| 流量漏斗 | 上游事务按条件/概率进入下游 | 不是独立 API RPS 保证 |
| 混合场景 | 多链路同时执行 | 明确全局/链路配额 |

例如浏览 1000 TPS，20% 进入详情，详情中的 10% 下单，理想无失败下详情 200 RPS、下单 20 RPS；每事务单次访问且无重试是假设。若登录→下单→查询→撤单每事务 4 请求，目标 1000 事务 TPS 对应理想 4000 RPS，但失败、分支和重试会改变实际请求量。RPS 表示实际请求数/秒，TPS 表示明确定义的事务数/秒，WS/Kafka 消息用 msg/s；不能混用。

| 负载模式 | 定义 |
|---|---|
| VU | 固定并发虚拟用户，响应变慢时实际吞吐下降 |
| RPS | 开放式 API 到达率；独立 API 可单独配额 |
| TPS | 开放式事务到达率；链路内部请求受依赖约束 |
| 阶梯/突发/长稳 | 每个阶段显式 duration、target、ramp |
| 自适应 | 规则稳定窗口、AI 建议、硬上限；依赖在线调压，P1 |
| WS | connection target、connect/s、message/s 三维 |

独立 API 目标 RPS 不能用于强制改变同一串联事务的下游访问次数；若目标冲突，校验拒绝或要求拆分独立链路。分别记录 scheduled、started、dropped、sent、completed、success、pending。开放式模式记录排队/调度延迟，避免 coordinated omission 掩盖问题。


## 5. 统一 Test Spec 与执行语义

```yaml
apiVersion: performance.platform/v1
kind: PerformanceScenario
metadata: {name: trading-http, version: 3}
spec:
  environmentRef: sit:v2
  defaults:
    headersRef: trading-headers:v1
    authRef: hmac-auth:v3
    timeoutRef: standard-timeout:v2
    hookRef: trading-hooks-js:v4
  datasets:
    - ref: accounts:v5
      alias: account
      allocation: unique_per_vu
      exhaustion: stop_run
  chains:
    - id: trade
      engine: k6
      load: {unit: transaction_tps, mode: constant, target: 700}
      steps:
        - id: place
          apiRef: create-order:v2
          extract: {order_id: '$.data.orderId'}
          assert: [{path: '$.code', equals: 0}]
        - id: query
          apiRef: get-order:v3
          variables: {id: '${txn.order_id}'}
        - id: cancel
          apiRef: cancel-order:v1
          variables: {id: '${txn.order_id}'}
          onFailure: stop_transaction
    - id: market
      engine: k6
      load: {unit: request_rps, mode: constant, target: 3000}
      steps: [{id: ticker, apiRef: ticker:v1}]
  durationSeconds: 600
  warmupSeconds: 60
  thresholds:
    - {scope: trade, metric: business_success_rate, op: ge, value: 0.999}
    - {scope: trade, metric: transaction_p99_ms, op: le, value: 200}
  runtimeRules:
    - {scope: trade, metric: business_success_rate, op: lt, value: 0.99, consecutiveWindows: 3, action: stop}
    - {scope: trade, metric: avg_rt_ms, op: gt, value: 500, consecutiveWindows: 5, action: alert}
  notifications: {on: [completed, failed, alert], webhookRef: feishu-trading, mail: false}
  sutProbes: [{nodeRef: probe-app-1, role: app}]
  safety: {maxRequestRps: 8000, maxDurationSeconds: 1800, maxConnections: 100000}
```

上述为拟议 DSL，不是原生引擎配置。Schema 使用 JSON Schema/Pydantic discriminated union：协议、节点类型、负载单位、版本引用、生命周期、变量及阈值均有约束；禁止未知字段；解析→引用展开→安全验证→能力验证→编译→静态检查→Smoke→冻结快照。编译器输出 script、依赖 manifest、operation 映射、metrics contract、控制能力声明。Native 模式用户自行实现业务语义和指标 SDK，平台只保证声明能力，不自动推断任意脚本 TPS。

thresholds 用于事后门禁，runtimeRules 用于运行中的告警或停止，两者独立（ADR 29）。运行期规则只使用窗口成功率、平均 RT、错误率这类精确聚合值，不使用分位区间。

节点：HTTP 请求、WS connect/send/subscribe/wait/close、gRPC Unary、Kafka produce/consume、extract/assert、timer、bounded loop、conditional/funnel、parallel/join、setup/teardown、受控 hook。首期结构化树而非自由 DAG，复杂 Streaming 和异步关联采用原生脚本。调试结果包含实际请求、响应（截断脱敏）、耗时、变量、断言、失败步骤。高风险调试仍走白名单及副作用审批。

## 6. 技术架构

```mermaid
flowchart TB
 UI[Vue3 / Element Plus / ECharts / Monaco]
 CI[CI/CD CLI or REST]
 MCP[Optional MCP Server - disabled]
 UI --> API[FastAPI modular server]
 CI --> API
 MCP --> API
 API --> DOMAIN[Asset / Scenario / Run / Baseline / RBAC / Report]
 API --> AI[AI Orchestrator / Runtime / Skills / MCP Client]
 AI --> TOOL[Internal Tool Registry / Policy]
 TOOL --> DOMAIN
 DOMAIN --> PG[(PostgreSQL)]
 DOMAIN --> FS[(Artifact Storage)]
 DOMAIN --> S[Scheduler / Engine Adapter]
 S --> G[Agent Gateway mTLS]
 G --> K[K8s Runner]
 G --> V[VM / Physical Runner]
 K --> E[k6 / Locust]
 V --> E2[k6 / Locust]
 E --> TARGET[Authorized target APIs]
 E2 --> TARGET
 K --> T[Telemetry Ingest]
 V --> T
 P[Runner probe on SUT hosts] --> T
 API --> T
 T --> CH[(ClickHouse metrics / logs)]
 CH --> Q[Query / Aggregation]
 Q --> API
```

不存在读取被测服务应用内部指标或 Trace 的收集链路。被测主机的 CPU、内存、网络、磁盘、TCP 重传由可选的 Runner probe 采集（ADR 28）。平台 API 自身的访问日志、延迟、队列、错误、数据库连接池状态和 Runner 资源可采集；被测 API 的响应与业务事件由客户端观测。对外 REST/CI/MCP 均是可选使用方式，非独立部署依赖。

| 层 | 技术/实施方式 |
|---|---|
| 前端 | Vue 3/TS/Element Plus/ECharts/Monaco，REST + SSE |
| 控制面 | FastAPI、SQLAlchemy、Alembic、Pydantic；同仓模块化单体，API、Scheduler、Gateway、Ingest、Web 在 Lite/Standard 合并为单进程，Enterprise 可按进程拆分；AI worker 独立进程 |
| 调度 | PostgreSQL 行锁、SKIP LOCKED、租约、Outbox；不将遥测写入任务队列 |
| Runner | Go、Native/Container/K8s 执行适配，gRPC/mTLS、进程组/cgroup、跨 OS 资源采集；probe 角色只采集被测主机指标，不接收发流任务 |
| 引擎 | k6/Locust，固定镜像 digest，xk6 Kafka 候选 |
| 数据面 | 独立有界 Telemetry Ingest + ClickHouse；与控制流隔离 |
| 业务数据 | PostgreSQL，默认本地文件存储、可选 S3 兼容适配 |
| AI | 原生工作流（LangGraph 候选）、Runtime Adapter、模型网关、Skill/MCP Registry |
| 安全 | 项目 RBAC、密钥加密、隔离容器、目标白名单、配额、审计 |

控制面模块边界：identity、projects、environments、api_catalog、common_profiles、datasets、scripts、scenarios、plans、runs、scheduler、engines、runners、telemetry_query、reports、baselines、ci、ai、policies、audit。禁止模块绕过领域服务直接修改其他模块表；长任务异步执行，API 不阻塞等待压测结束。首期不部署 Redis/RabbitMQ/Prometheus/Grafana/Loki/Tempo/Jaeger。运行时依赖限定为容器运行时、PostgreSQL、ClickHouse、k6，Locust 随完整版按需启用；清单之外的组件须有独立 ADR（ADR 31）。

### 6.1 引擎能力和适配器

| 能力 | k6 | Locust |
|---|---|---|
| HTTP | 原生 | 原生 |
| WS | 原生，优先验证 k6/websockets | 自定义客户端 |
| gRPC | 原生，Streaming 专项验证 | 自定义客户端 |
| Kafka | xk6 扩展 | Python 客户端 |
| 开放负载 | 原生迭代到达率 | 自研限速 |
| 封闭负载 | 原生 | 原生 |
| 分布式 | Execution Segment，由 Runner Pod 调度（ADR 25） | Master/Worker |
| 在线 TPS | 自研扩展，P1 待 POC | 自研扩展，P1 待 POC |
| 在线 VU | REST API 调整 VU 数（P0） | 控制适配 |
| 业务 SDK | JS/TS/Go | Python |

引擎决策（ADR 22、23）：结构化 DSL 只编译到 k6，Locust 以原生脚本模式运行，不实现 Locust 编译器。基础版的在线控制限于暂停、恢复、停止和 VU 数调整，这些是 k6 REST API 的原生能力，Runner 启动 k6 时用 `--address` 只在本地回环开启该接口；固定、阶梯、突发负载通过预先编排的 ramping-arrival-rate 阶段实现。到达率（RPS/TPS）的在线任意调整为 P1，须在 W3–4 用 xk6 扩展或 Go 专用执行器通过 POC 后才开放，在此之前能力声明返回 ENGINE_CAPABILITY_UNSUPPORTED。

一个计划支持多个子任务、不同引擎，以 run_group_id 汇总；不要求单进程加载两个引擎。引擎能力声明必须区分原生、扩展、不支持。未知能力返回 ENGINE_CAPABILITY_UNSUPPORTED。

```python
from typing import Protocol
class EngineAdapter(Protocol):
    async def capabilities(self) -> dict: ...
    async def validate(self, spec: dict) -> dict: ...
    async def compile(self, spec: dict) -> dict: ...
    async def estimate_resources(self, spec: dict) -> dict: ...
    async def prepare(self, run: dict) -> dict: ...
    async def start(self, run_id: str) -> dict: ...
    async def update_workload(self, run_id: str, revision: int, workload: dict) -> dict: ...
    async def stop(self, run_id: str, graceful: bool) -> dict: ...
    async def status(self, run_id: str) -> dict: ...
    async def collect_artifacts(self, run_id: str) -> dict: ...
```

引擎镜像：k6-standard、k6-kafka、locust-business，固定 digest、依赖、SBOM、漏洞扫描，不允许 AI 在执行节点临时安装未知依赖。k6 AGPL 合规需评估。


k6 是默认 HTTP 引擎，基础版只交付 k6（ADR 30）；Locust 用于 Python 业务 SDK 和复杂状态机，随完整版交付。k6 arrival-rate 是迭代到达率，不是多步骤请求总 RPS；Locust wait_time/constant_throughput 也不是全局精确开放速率。动态速率必须验证自定义本地 pacing、预分配容量或引擎扩展，不能把 k6 REST API 当任意实时 RPS 控制器。原生脚本未集成控制 SDK 时只提供其实际支持的操作。能力字段：protocols、load_units、runtime_controls、distributed_modes、metrics_schema_version、supported_hooks、max_certified_capacity。不同执行镜像签名及 SBOM，扩展版本兼容性、AGPL 合规单独评审。

### 6.2 调度、任务生命周期与故障

Go Runner 负责注册、认证、心跳、资源、镜像/脚本准备、执行、停止、清理、租约、上传。K8s 上的发流一律使用 Runner Pod 形态（ADR 25），不使用 k6 Operator TestRun 直接发流；Locust 使用专属 Master/Worker；VM/物理机使用容器或受控进程。跨资源池 k6 使用 Execution Segment 与启动屏障。每个分片仅归一个调度模式所有。V1.2 Native 用于可信本地脚本；Container/K8s 用于隔离执行，其中 K8s 执行模式为 P1。共享物理宿主的逻辑 Runner 按宿主总预算调度，详见第19章。

调度过滤：节点健康、引擎能力、网络可达、资源余量、权限、节点标签、项目配额。评分：0.35 CPU + 0.25 内存 + 0.20 网络 + 0.10 均衡 + 0.10 历史稳定性，各维度 0–100。

```mermaid
sequenceDiagram
 participant A as API
 participant S as Scheduler
 participant D as PostgreSQL
 participant G as Gateway
 participant R as Runner
 A->>D: 保存执行快照
 A->>S: 提交任务
 S->>D: 原子分配租约
 S->>G: Prepare
 G->>R: 下发分片
 R-->>G: READY
 G-->>S: 汇总准备状态
 S->>G: 统一启动时间
 G->>R: START
 R-->>G: 心跳/状态/ACK
```

故障：心跳丢失标 SUSPECT；Worker 崩溃默认降级或停止；Scheduler 重启从持久化恢复；Gateway 重启重连对账；AI 崩溃不影响发流；指标缺失暂停升压；控制面失联本地租约过期停止；禁止无审批自动补压或重放下单请求。资源租约事务锁及 fencing token 防止重复执行，失联情况下必须靠本地租约和进程终止保障。


状态机：CREATED → VALIDATING → WAIT_APPROVAL/QUEUED → PREPARING → RUNNING ↔ DEGRADED → STOPPING/COLLECTING → ANALYZING → COMPLETED/PARTIAL/FAILED；待执行状态可 CANCELED。执行状态与 PASS/FAIL/INCONCLUSIVE 门禁分离。任务取消、超时、停止均须完成清理；已发送订单不自动重放。计划快照包含公共配置、参数数据、环境、镜像、编译产物、阈值、运行版本及安全策略，不记录秘密值。分片启动屏障、时间同步、配额按节点容量分配；所有指令 command_id/revision/fencing token；租约过期后本地停止，失联不得自动补发造成超额流量。

运行期规则（ADR 29）由控制面按 1 秒指标窗口确定性计算：指标为窗口成功率、平均 RT、错误率，连续 N 个窗口越限后执行告警或停止；停止复用手动停止的命令路径和停流时限（正常 ≤5s）。规则、阈值和窗口数随执行快照冻结，运行中不可修改；遥测缺失的窗口不计入连续计数并记录事件。通知通过平台出站 Webhook 发送，发送结果写入通知记录；通知失败不回滚也不阻塞停流。

## 7. 10 万 WS 专项

生命周期：CONNECTING → AUTHENTICATING → SUBSCRIBING → ACTIVE → CLOSING → CLOSED；失败进入 BACKOFF 后限速重连。

独立控制连接目标、建连速率、鉴权、订阅、消息 TPS 和重连上限。20 秒 Ping，加入抖动；本地令牌桶执行每 Worker 配额，避免每请求访问 Redis。单调 revision，明确指令已接收与已应用的区别。

资源规划假设：单 Worker 实测上限 10,000（待测），使用率 70%，则 ceil(100000/7000)=15 执行 Worker，另 1 备用；每执行 Worker 约 6667 连接。建议初始每 Worker 8 vCPU/16 GiB，总配置 128 vCPU/256 GiB（含备用）。FD ≥65536，建连 500–2000/s 分阶段验证，NTP/Chrony 同步。

在 10,000 业务 TPS、每笔 3 条推送、512 Byte 平均消息假设下：业务收发 40,000 msg/s，心跳 5,000 Ping/s + 5,000 Pong/s，业务净带宽约 163.84 Mbps（不含 TLS、协议及额外 ACK）。每连接增量内存若为 128 KiB，则总增量约 12.21 GiB，不包含 VU、进程、TLS 和缓存。以上均非实测。

限制：FD、临时端口及四元组、SNAT/NAT/Conntrack、TLS CPU、网卡及软中断、TIME_WAIT、重连风暴、运行时 GC 和缓存。动态 HTTP TPS 需扩展或预分配执行容量；WS 连接和消息各自控制。若 k6 POC 无法满足连接密度/控制能力，再评估 Go 专用 WS 执行器。


## 8. 内置指标、日志与 ClickHouse 数据面

### 8.1 采集范围

| 数据 | 指标/字段 | 来源 |
|---|---|---|
| 请求 | scheduled/sent/completed/success/error/timeout/dropped/pending、bytes、RT | 引擎 SDK |
| 业务 | 事务 TPS、成功率、业务码、断言、业务完成延迟 | 引擎 SDK |
| WS | ready/active、connect/s、reconnect、Ping RTT、消息收发、缺失/重复 | 客户端 |
| gRPC | RPC count、status、stream messages、latency | 客户端 |
| Kafka | produce ACK、consume count、消息关联延迟、授权客户端可获取的 consumer lag | 客户端 |
| Runner | CPU、RSS、FD、网络、调度延迟、磁盘、引擎退出 | Go Runner |
| 被测端主机 | CPU、内存、网络收发、磁盘读写与空间、TCP 重传 | Runner probe（可选） |
| 平台 | API RT/状态码、任务队列、Gateway 连接、写入延迟、丢样 | 平台服务 |
| 日志 | 引擎 stderr/stdout、错误分类、采样请求响应、平台运行 | 平台自身 |

不采集 SUT 的 JVM、数据库、中间件内部指标、内部日志、Span 或 Trace；不提供 Trace UI/API。被测主机的 CPU、内存、网络、磁盘、TCP 重传由 Runner probe 采集（ADR 28），默认 5 秒一个采样点，写入 perf_gauge：node_id 为 probe 节点 ID，dimension 标注环境内角色（app、db、cache 等）。probe 的采样开销目标为被测主机 CPU 的 1% 以内，在 P29 实测。客户端关联 ID 仅用于订单/消息匹配，并非分布式调用链。Kafka Lag 仅在测试账号授权且客户端可查询时展示。

外部指标外链（ADR 27）：环境配置可登记现有监控系统的只读面板地址模板，报告页按运行时间窗和环境标签生成外链，供人工查看应用内部指标。平台不代理该请求，不采集、不存储返回数据。

### 8.2 写入与聚合

引擎每 1s 生成按 operation/shard/status 汇总的计数及统一延迟直方图；Runner 批量压缩上报，独立 ingest 服务按批写 CH。高频请求不直接 INSERT 单行；建议 1–5 秒或 5k–50k 行批次（实测调优）。指标优先于日志，独立队列、磁盘 spool 配额、退避和丢弃计数；高负载日志不允许阻塞发流。每个 batch 使用 run/shard/attempt/sequence 唯一 ID，接收 ACK 后再清理；重复/乱序处理与补传在 POC 验证。ClickHouse 普通 MergeTree 不提供唯一约束，不能将其当幂等数据库；指标查询先按逻辑键去重（argMax/latest），再聚合；物化聚合必须在去重后生成，避免重传双计数。数据 watermark 与 incomplete 标志贯穿报告。

统一单位：时间戳 UTC、duration_us 整数、bytes、计数。延迟直方图为非累积桶，schema v2（ADR 24）：100 微秒至 10 秒采用相对宽度不超过 5% 的对数桶（约 240 个，边界为 100 微秒乘以 1.05 的整数次幂并向上取整到微秒，因此每个桶的宽度允许比 5% 最多多 1 微秒），另设下限以下和溢出各一桶；schema v1 的固定边界（0、100、250、500、1000、2000、5000、10000、20000、30000、50000、75000、100000、150000、200000、300000、500000、1000000、2000000、5000000、10000000 微秒及 overflow）只保留给历史数据读取。每个 metric point 另带 slo_counts，按执行快照中冻结的 SLO 阈值列表的顺序，逐个记录耗时不超过该阈值的样本数。全局 ART=sum(duration)/sum(samples)，分位数对相同 schema 的桶计数求和后估算，禁止平均 Worker P99。k6/Locust 默认指标输出并不天然满足相同桶协议，需 SDK/output 扩展和契约测试。门禁判定口径：绝对阈值按 slo_counts 精确判定；相对退化和未配置精确计数的指标按分位区间判定，区间整体在限内为 PASS、整体在限外为 FAIL、跨越限值为 INCONCLUSIVE。报告中的分位以区间展示，点估计只作参考。精确计数独立于日志采样。成功率=success/(success+failed)，pending 单列，结束 drain 后超时归失败；发送 RPS 与完成 RPS、事务 TPS 分开；负载偏差=abs(actual-target)/target（target=0 单独判断）；达到目标但 dropped 或调度延迟过高时标记不可信。跨进程事件延迟需时钟同步误差界限，同进程使用单调时钟。

日志默认成功 1% 采样、错误优先且有预算，正文关闭；敏感字段脱敏后才能落盘。10k RPS、每条 2KiB、24h 全量约 1.77 TB（十进制，未压缩）；0.1% 错误全量+1% 成功约 19.46 GB，实际还需计入其他日志和索引。日志超限可聚合/降采样并展示 dropped，不以无限量错误日志保证全量保存。

### 8.3 ClickHouse 表结构草案

```sql
CREATE TABLE perf_metric_1s (
 project_id UUID, run_id UUID, workload_id UUID, shard_id UUID,
 attempt UInt32, seq UInt64, ts DateTime64(3,'UTC'),
 operation LowCardinality(String), protocol LowCardinality(String),
 metric_kind LowCardinality(String), status_class LowCardinality(String),
 histogram_schema UInt16, bucket_counts Array(UInt64), slo_counts Array(UInt64),
 scheduled UInt64, sent UInt64, completed UInt64, success UInt64,
 failed UInt64, timeout UInt64, dropped UInt64, duration_sum_us UInt64,
 duration_count UInt64, bytes_sent UInt64, bytes_received UInt64,
 ingest_version UInt64
) ENGINE=ReplacingMergeTree(ingest_version)
PARTITION BY toYYYYMM(ts)
ORDER BY (project_id,run_id,workload_id,shard_id,attempt,ts,operation,metric_kind,status_class,histogram_schema,seq)
TTL toDateTime(ts) + INTERVAL 90 DAY DELETE;

CREATE TABLE perf_gauge (
 project_id UUID, run_id UUID, node_id UUID, ts DateTime64(3,'UTC'),
 metric LowCardinality(String), dimension LowCardinality(String),
 value Float64, seq UInt64, ingest_version UInt64
) ENGINE=ReplacingMergeTree(ingest_version)
PARTITION BY toYYYYMM(ts)
ORDER BY (project_id,run_id,node_id,metric,dimension,ts,seq)
TTL toDateTime(ts) + INTERVAL 90 DAY DELETE;

CREATE TABLE perf_log (
 project_id UUID, run_id UUID, shard_id UUID, event_id UUID,
 ts DateTime64(3,'UTC'), source LowCardinality(String),
 level LowCardinality(String), operation LowCardinality(String),
 error_code LowCardinality(String), request_id String,
 message String, attributes_json String, sample_rate Float32,
 ingest_version UInt64
) ENGINE=ReplacingMergeTree(ingest_version)
PARTITION BY toYYYYMM(ts)
ORDER BY (project_id,run_id,ts,source,shard_id,event_id)
TTL toDateTime(ts) + INTERVAL 30 DAY DELETE;
```

键必须在重传中稳定；attempt 变化意味着独立执行，不可覆盖旧尝试。表结构为单节点设计草案，Enterprise 使用 ReplicatedMergeTree/分布式表时需另行验证 Keeper、路由、复制、去重、故障切换。查询使用参数化 SQL、项目过滤、时间窗、行数/内存/超时限制。分钟汇总通过封窗重算并版本化，保留 1 年；最终报告及基线持久化到 PostgreSQL/文件，原始遥测过期不影响基线摘要。平台全局日志可采用专用 system run UUID 或独立表，不能伪造任务归属。不要用订单 ID、完整 URL、错误正文作为低基数指标维度。probe 指标的 metric 和 role 取值限定为平台枚举，不引入高基数标签。

## 9. AI Agent 生态与运行管理

### 9.1 分层能力

| 对象 | 职责 | 设计 |
|---|---|---|
| Model Provider | 模型调用 | OpenAI-compatible、Anthropic 等适配，本地 vLLM/Ollama 端点；能力/预算/超时 |
| Agent Runtime | 推理循环及工具使用 | 内置确定性工作流为默认；第三方独立进程/容器适配 |
| Skill | 可复用任务说明与资源 | SKILL.md、references、scripts、manifest、版本/哈希 |
| MCP Client | 连接授权工具服务器 | stdio 或 Streamable HTTP，工具发现、allowlist、认证、健康检查 |
| MCP Server | 外部 Agent 调用平台 | 默认关闭、显式启用、项目级 scope |
| Tool Registry | 内部领域工具 | 统一 schema、权限、审批、审计、幂等 |
| Workflow | 场景生成到报告 | 持久化 checkpoint、失败恢复、人工确认 |

参考 Hermes Agent 的 Skills/会话及 MCP 管理，oh-my-pi 的多来源 Skills 发现和配置优先级，Claude Code 的可复用 Skill、MCP 和代理式执行。参考 DeepSeek Harness 相关 oh-my-dsh 插件生态；用户写的“DSHoh-my-pi”可能指 DSH 与 oh-my-pi 或 oh-my-dsh，未确认具体仓库，不将其作为已支持运行时。第三方兼容性不能靠统一 OpenAI API 保证，须逐个适配及验证。

| Runtime 候选 | 集成路线 | 优先级 |
|---|---|---|
| Built-in | Python workflow + internal tool registry，控制性最好 | P0 |
| Hermes Agent | 独立 Runtime Adapter，验证 CLI/接口、会话/取消、MCP 与并发 | P1 POC，三个候选最多选 1 个（ADR 26） |
| Claude Code | 官方支持的非交互执行/SDK 路径，验证许可与认证 | P1 POC，三个候选最多选 1 个（ADR 26） |
| oh-my-pi | 独立进程，验证稳定机器接口、插件/Skill 管理、退出控制 | P1 POC，三个候选最多选 1 个（ADR 26） |
| DSH/oh-my-dsh | 具体项目确认后适配，先验证机器接口及许可 | P2/待确认 |

不能承诺这些 Runtime 全部已兼容，也不应将第三方 CLI 嵌入发压 Worker。Adapter contract：discover_capabilities、validate_config、start_session、run_task、stream_events、cancel、resume（可选）、health、close；统一事件 text_delta/tool_request/tool_result/artifact/error/usage/finished。第三方工具调用通过授权代理或受限 MCP 网关；禁止绕开审批直接操作 Runner、数据库、Docker socket。Runtime 若无法满足权限隔离，只能用于离线生成草稿，不能启用执行工具。

### 9.2 产品管理及安全

模型页：名称、provider、base URL、model、secret ref、context、tool calling、结构化输出、预算、连通性测试；禁止任意端点访问内部元数据服务。Agent 页：runtime 类型、镜像/版本、项目授权、默认模型、workspace、并发、超时、日志、启停。Skills 页：内置目录、ZIP/受信 Git 导入、SKILL.md 预览、依赖、权限、版本、激活/停用、回滚、冲突优先级（项目显式绑定 > 团队批准 > 内置默认）；禁止自动启用下载来的脚本。MCP 页：transport、server URL/命令模板、SecretRef、tools list、allowlist、连通性、审批、超时、审计；stdio 仅运行批准镜像/命令，不接受任意 Shell。外部 MCP Client 和 Runtime 默认未配置，不影响离线核心功能。MCP Server 默认关闭，内部工具无需 MCP 协议即可运行。

Agent 工作流：理解需求→检索平台接口/脚本/参数/历史报告→输出结构化方案→生成 DSL/native→静态验证→低负载调试→最多 3 次自动修复→资源估算→审批→正式运行→实时规则控制+AI 建议→证据化报告→审核基线。AI 不参与毫秒级发流；模型失联不影响执行、安全停止和普通报告。AI 分析只能依据客户端、平台及 probe 主机指标，根因输出区分 observation、correlation、hypothesis、confirmed_by_retest；不可虚构服务端证据。

内置 Skills：HTTP 场景设计、公共鉴权/HMAC、参数化、漏斗、k6、Locust、WS、gRPC、Kafka、脚本验证/修复、负载规划、基线比较、性能报告、客户端瓶颈分析。每个 Skill 带输入/输出 Schema、工具清单、参考模板、评估样例。AI 工作台支持对话及运行进度；Copilot 从当前 API/场景/报告引用最小必要上下文；所有生成结果可编辑、对比、保存草稿。禁止把明文密钥/完整敏感响应发送给云模型。

## 10. CI/CD 与版本迭代性能基线

CI 服务账号通过 REST/CLI 提交已发布计划，传 repository、branch、commit_sha、build_id、release_version、environment、baseline_policy，返回 run_id 并轮询或接收签名回调。默认不开公网回调，目的地址须白名单。CI 可发起获预授权的低风险固定负载；超配额/新环境仍审批。平台不需要部署 Jenkins/GitLab 等才能运行。

可比指纹：场景版本及内容 hash、API/公共配置/参数版本、协议、负载模型及阶段、引擎版本、资源池规格、网络区域、SUT 环境标识、预热/采样/统计口径、测试数据策略；候选版本的应用代码版本允许变化（正是比较目标）。其他差异应按策略判定可比、需人工审核或不可比。基线为已审核有效报告不可变快照，不自动用失败版本覆盖。建议同条件至少 3 次运行，基线取中位数并保存每次报告/波动范围；不同负载不直接比较 P99。

门禁：绝对 SLO + 相对退化 + 数据可信度。例如 P99≤200ms 且相对基线增幅≤10%，成功率≥99.9%，稳态目标偏差≤5%，无引擎饱和、无显著遥测缺失；阈值是建议。绝对阈值按 SLO 阈值精确计数判定；相对退化按分位区间判定，区间跨越限值返回 INCONCLUSIVE（ADR 24）。低样本量、基线为零、数据缺失或不可比返回 INCONCLUSIVE，不默认 PASS。首次运行没有基线时只评绝对阈值，标注 NO_BASELINE；经审核创建基线。基线可按服务/场景/分支/环境/负载维护多个版本。禁止用平均 P99 作为全局分位数。

```yaml
# Jenkins/GitLab 等均可调用；示意 CLI，待实现
performance_gate:
  plan: trading-regression:v5
  environment: sit
  baseline: trading-main-approved
  version: ${CI_COMMIT_SHA}
  fail_on: [FAIL, INCONCLUSIVE]
  timeout_seconds: 3600
```

CLI 约定：perfctl run --plan ... --commit ... --idempotency-key ...；perfctl wait --run-id ... --timeout ...；perfctl gate --run-id ... --json。退出码 0=PASS，1=FAIL，2=INCONCLUSIVE，3=平台/API错误，4=超时。等待超时不隐式取消正在运行任务，流水线可显式 stop。报告输出 JSON/JUnit/HTML，JUnit 中清晰区分环境异常与性能失败。版本趋势展示基线与候选的 TPS、ART、P95/P99、成功率、资源消耗及负载指纹。

## 11. PostgreSQL 数据库详细设计

### 11.1 领域关系

```mermaid
erDiagram
 PROJECT ||--o{ API_DEFINITION : owns
 API_DEFINITION ||--o{ API_VERSION : versions
 PROJECT ||--o{ COMMON_PROFILE : owns
 COMMON_PROFILE ||--o{ PROFILE_VERSION : versions
 PROJECT ||--o{ DATASET : owns
 DATASET ||--o{ DATASET_VERSION : versions
 PROJECT ||--o{ SCRIPT : owns
 SCRIPT ||--o{ SCRIPT_VERSION : versions
 PROJECT ||--o{ SCENARIO : owns
 SCENARIO ||--o{ SCENARIO_VERSION : versions
 SCENARIO_VERSION ||--o{ SCENARIO_CHAIN : defines
 SCENARIO_CHAIN ||--o{ SCENARIO_STEP : defines
 PROJECT ||--o{ TEST_PLAN : owns
 TEST_PLAN ||--o{ PLAN_VERSION : versions
 PLAN_VERSION ||--o{ PLAN_WORKLOAD : includes
 PLAN_WORKLOAD }o--|| SCENARIO_VERSION : references
 PLAN_VERSION ||--o{ TEST_RUN : executes
 TEST_RUN ||--o{ RUN_WORKLOAD : includes
 RUN_WORKLOAD ||--o{ RUN_SHARD : splits
 RESOURCE_POOL ||--o{ RUNNER_NODE : contains
 RUNNER_NODE ||--o{ RESOURCE_LEASE : reserves
 RUN_SHARD ||--o{ RESOURCE_LEASE : allocates
 TEST_RUN ||--o{ WORKLOAD_REVISION : adjusts
 TEST_RUN ||--o{ RUN_EVENT : records
 TEST_RUN ||--o{ RUN_ARTIFACT : produces
 TEST_RUN ||--o| PERFORMANCE_REPORT : generates
 TEST_RUN ||--o{ CI_EXECUTION : links
 PERFORMANCE_REPORT ||--o{ BASELINE_VERSION : establishes
 PROJECT ||--o{ AI_SESSION : owns
 AI_SESSION ||--o{ AI_WORKFLOW : executes
 AI_WORKFLOW ||--o{ AI_TOOL_CALL : records
```

### 11.2 表清单及字段约束

通用规范：UUID 主键；所有项目对象 project_id；UTC timestamptz；created_by/created_at/updated_at；发布版本不可变；软删除不影响已发布引用；项目内唯一名称；跨项目 FK 或领域校验防越权；状态字段枚举/CHECK；数据库迁移使用 Alembic。以下是逻辑表定义，非已执行迁移。

| 表 | 核心字段及索引 |
|---|---|
| users, roles, project_members | user/role/project；unique(project_id,user_id,role_id) |
| projects | name, slug, quota_json, status；unique(slug) |
| environments, environment_versions | name, base_urls, approved_targets, external_dashboard_url_template, config_version |
| environment_targets | environment_id, scheme, hostname, port, cidr, allowed |
| secret_refs | project_id, encrypted_payload, key_id, rotation_version；只向授权运行注入 |
| api_definitions, api_versions | api_id, version, request_spec_json, checksum, status；unique(api_id,version) |
| common_profiles, profile_versions | kind=header/auth/timeout/tls/hook/assertion, spec_json, compatibility, version |
| scripts, script_versions | engine_type, language, artifact_id, digest, dependency_manifest, validation |
| artifacts | storage_key, bytes, sha256, content_type, retention, project_id |
| datasets, dataset_versions | artifact_id, format, row_count, columns, join_key, checksum, status |
| dataset_bindings | scenario_version_id, dataset_version_id, alias, allocation_mode, exhaustion, join_spec |
| dataset_allocations | run_id, dataset_version_id, shard_id, range_start/end, attempt, lease_state |
| test_accounts, account_leases | secret_ref, pool_id, run_id, shard_id, fencing_token, expires_at, quarantine |
| scenarios, scenario_versions | mode, spec_json, schema_version, digest, compiler_version |
| scenario_chains | scenario_version_id, stable_key, order_no, load_spec, setup_spec |
| scenario_steps | chain_id, parent_step_id, order_no, type, api_version_id, overrides, control_spec |
| test_plans, plan_versions, plan_workloads | scenario_version_id, environment_version_id, load_policy, thresholds |
| engine_profiles | type, version, digest, capabilities, metrics_schema, SBOM |
| resource_pools, runner_nodes | type, labels, version, status, capacity, heartbeat, role=load/probe |
| test_runs, run_workloads, run_shards | frozen_spec, state, attempt, allocation, revision, timestamps |
| resource_leases | shard_id, node_id, CPU/memory/FD/network, fencing token, TTL |
| workload_revisions | run_id, revision, desired/applied state, approval, source |
| run_events, run_artifacts | sequence, event_type, payload; artifact_id, category |
| performance_reports, run_metric_summaries | run_id, verdict, completeness, KPI JSON, report version, comparison fingerprint |
| performance_baselines, baseline_versions | scope, approved_report_ids, fingerprint, aggregate summary, approved_by |
| baseline_policies | absolute and relative thresholds, comparability policy, version |
| ci_executions | run_id, repository, branch, commit_sha, build_id, release_version, policy_id, gate_result |
| service_accounts | token_hash, scopes, project_id, expires_at, revoked_at |
| model_providers, model_profiles | provider, endpoint, secret_ref, capabilities, budgets, enabled |
| agent_runtimes, agent_runtime_versions | adapter_type, image_digest, manifest, capabilities, status |
| skills, skill_versions, skill_bindings | source, artifact_id, checksum, permissions, project_id, priority |
| mcp_connections, mcp_tool_policies | transport, endpoint/approved_command, secret_ref, allowlist, enabled |
| ai_sessions, ai_workflows, ai_tool_calls, ai_analyses | model/runtime/skill versions, checkpoint, tool_args redacted, evidence, usage |
| policy_rules, approval_requests, audit_logs | target/scope, decision, actor, resource, before/after redacted |
| scheduled_jobs, task_queue, outbox_events | due_at, state, attempts, lease, idempotency, payload |
| runtime_rules, rule_events | run_id, scope, metric, operator, threshold, consecutive_windows, action, snapshot version；窗口区间、观测值、已执行动作 |
| notification_channels, notification_deliveries | project_id, type=webhook/mail, encrypted endpoint, events；run_id, event, status, attempts, error |
| sut_probes | environment_id, node_ref, runner_node_id, role, enabled |

版本 JSON 是唯一权威编辑源；scenario_chains/steps 为同事务生成的结构化索引投影，不允许单独更新造成漂移。对大型参数文件仅保存 metadata 和对象路径，不存行正文于 PostgreSQL。任务队列不是遥测存储。

### 11.3 核心 DDL（保留 V1.0 执行表，更新资产和 AI）

```sql
CREATE TABLE scripts (
 id UUID PRIMARY KEY, project_id UUID NOT NULL, name VARCHAR(128) NOT NULL,
 engine_type VARCHAR(32) NOT NULL, description TEXT, created_by UUID NOT NULL,
 created_at TIMESTAMPTZ DEFAULT NOW(), updated_at TIMESTAMPTZ DEFAULT NOW(), deleted_at TIMESTAMPTZ
);
CREATE TABLE script_versions (
 id UUID PRIMARY KEY, script_id UUID NOT NULL REFERENCES scripts(id),
 version INTEGER NOT NULL CHECK(version>0), status VARCHAR(20) NOT NULL,
 object_key TEXT NOT NULL, content_sha256 CHAR(64) NOT NULL, language VARCHAR(20) NOT NULL,
 dependencies JSONB NOT NULL DEFAULT '{}', validation_result JSONB, created_by UUID NOT NULL,
 created_at TIMESTAMPTZ DEFAULT NOW(), published_at TIMESTAMPTZ, UNIQUE(script_id,version)
);
CREATE TABLE test_runs (
 id UUID PRIMARY KEY, project_id UUID NOT NULL, plan_version_id UUID NOT NULL, environment_id UUID NOT NULL,
 name VARCHAR(128) NOT NULL, status VARCHAR(32) NOT NULL, verdict VARCHAR(20),
 execution_snapshot JSONB NOT NULL, snapshot_sha256 CHAR(64) NOT NULL,
 trigger_type VARCHAR(20) NOT NULL, triggered_by UUID NOT NULL, idempotency_key VARCHAR(128),
 target_connections BIGINT, target_tps NUMERIC(18,2), state_revision BIGINT DEFAULT 0,
 control_revision BIGINT DEFAULT 0, queued_at TIMESTAMPTZ, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
 error_code VARCHAR(64), error_message TEXT, created_at TIMESTAMPTZ DEFAULT NOW(), UNIQUE(project_id,idempotency_key)
);
CREATE INDEX idx_test_runs_project_time ON test_runs(project_id,created_at DESC);
CREATE INDEX idx_test_runs_status ON test_runs(status);
CREATE TABLE runner_nodes (
 id UUID PRIMARY KEY, resource_pool_id UUID NOT NULL, node_name VARCHAR(128) NOT NULL,
 node_type VARCHAR(20) NOT NULL, status VARCHAR(20) NOT NULL, agent_version VARCHAR(32), os_type VARCHAR(32), architecture VARCHAR(32),
 cpu_millicores INTEGER NOT NULL, memory_bytes BIGINT NOT NULL, fd_capacity BIGINT, network_capacity_mbps INTEGER,
 capabilities JSONB NOT NULL DEFAULT '{}', labels JSONB NOT NULL DEFAULT '{}', registered_at TIMESTAMPTZ DEFAULT NOW(), last_heartbeat_at TIMESTAMPTZ
);
CREATE TABLE run_shards (
 id UUID PRIMARY KEY, run_workload_id UUID NOT NULL, runner_node_id UUID REFERENCES runner_nodes(id),
 shard_index INTEGER NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, engine_profile_id UUID NOT NULL,
 engine_image_digest TEXT NOT NULL, status VARCHAR(32) NOT NULL, target_connections BIGINT DEFAULT 0,
 target_rate NUMERIC(18,2) DEFAULT 0, execution_spec JSONB NOT NULL, applied_revision BIGINT DEFAULT 0,
 started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, last_heartbeat_at TIMESTAMPTZ, exit_code INTEGER, error_message TEXT,
 UNIQUE(run_workload_id,shard_index,attempt)
);
CREATE TABLE resource_leases (
 id UUID PRIMARY KEY, runner_node_id UUID NOT NULL REFERENCES runner_nodes(id), run_shard_id UUID NOT NULL REFERENCES run_shards(id),
 cpu_millicores INTEGER NOT NULL, memory_bytes BIGINT NOT NULL, connection_capacity BIGINT DEFAULT 0, bandwidth_mbps INTEGER,
 fencing_token BIGINT NOT NULL, status VARCHAR(20) NOT NULL, expires_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE UNIQUE INDEX uq_active_shard_lease ON resource_leases(run_shard_id) WHERE status='ACTIVE';
CREATE TABLE workload_revisions (
 id UUID PRIMARY KEY, run_id UUID NOT NULL REFERENCES test_runs(id), revision BIGINT NOT NULL,
 previous_workload JSONB NOT NULL, desired_workload JSONB NOT NULL, source VARCHAR(20) NOT NULL,
 requested_by UUID, reason TEXT NOT NULL, status VARCHAR(20) NOT NULL, approval_id UUID,
 created_at TIMESTAMPTZ DEFAULT NOW(), applied_at TIMESTAMPTZ, UNIQUE(run_id,revision)
);
CREATE TABLE ai_workflows (
 id UUID PRIMARY KEY, project_id UUID NOT NULL, session_id UUID, run_id UUID REFERENCES test_runs(id),
 workflow_type VARCHAR(32) NOT NULL, status VARCHAR(20) NOT NULL, model_name VARCHAR(128), skill_versions JSONB,
 input_context JSONB, output_result JSONB, input_tokens BIGINT DEFAULT 0, output_tokens BIGINT DEFAULT 0,
 started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, error_code VARCHAR(64), created_at TIMESTAMPTZ DEFAULT NOW()
);
```


补充 DDL 草案（与上述表按迁移顺序创建；projects 等基础表先行）：

```sql
CREATE TABLE common_profiles (
 id UUID PRIMARY KEY, project_id UUID NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('header','auth','timeout','tls','hook','assertion')),
 name TEXT NOT NULL, UNIQUE(project_id,kind,name)
);
CREATE TABLE profile_versions (
 id UUID PRIMARY KEY, profile_id UUID NOT NULL REFERENCES common_profiles(id),
 version INT NOT NULL CHECK(version>0), status TEXT NOT NULL,
 spec JSONB NOT NULL, checksum CHAR(64) NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE(profile_id,version)
);
CREATE TABLE dataset_versions (
 id UUID PRIMARY KEY, dataset_id UUID NOT NULL, version INT NOT NULL,
 artifact_id UUID NOT NULL, checksum CHAR(64) NOT NULL, row_count BIGINT NOT NULL CHECK(row_count>=0),
 columns JSONB NOT NULL, format TEXT NOT NULL CHECK(format IN ('csv','jsonl')),
 UNIQUE(dataset_id,version)
);
CREATE TABLE dataset_allocations (
 id UUID PRIMARY KEY, run_id UUID NOT NULL REFERENCES test_runs(id),
 dataset_version_id UUID NOT NULL REFERENCES dataset_versions(id),
 shard_id UUID NOT NULL REFERENCES run_shards(id), start_row BIGINT NOT NULL,
 end_row BIGINT NOT NULL, state TEXT NOT NULL,
 CHECK(start_row>=0 AND end_row>start_row)
);
-- 分配事务锁定 run + dataset allocation cursor，保证唯一模式的行段不交叠；不回收已消费行。
CREATE TABLE task_queue (
 id UUID PRIMARY KEY, task_type TEXT NOT NULL, dedupe_key TEXT NOT NULL UNIQUE,
 payload JSONB NOT NULL, state TEXT NOT NULL, due_at TIMESTAMPTZ NOT NULL,
 lease_until TIMESTAMPTZ, owner TEXT, attempts INT NOT NULL DEFAULT 0,
 max_attempts INT NOT NULL DEFAULT 5, last_error TEXT
);
CREATE INDEX task_queue_ready ON task_queue(due_at) WHERE state='READY';
CREATE TABLE baseline_versions (
 id UUID PRIMARY KEY, baseline_id UUID NOT NULL, version INT NOT NULL,
 fingerprint CHAR(64) NOT NULL, report_ids UUID[] NOT NULL,
 summary JSONB NOT NULL, approved_by UUID NOT NULL,
 approved_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE(baseline_id,version)
);
CREATE TABLE ci_executions (
 id UUID PRIMARY KEY, run_id UUID NOT NULL REFERENCES test_runs(id),
 project_id UUID NOT NULL, repository TEXT NOT NULL, branch TEXT NOT NULL,
 commit_sha TEXT NOT NULL, build_id TEXT NOT NULL, release_version TEXT,
 policy_version_id UUID NOT NULL, gate_result JSONB,
 UNIQUE(project_id,repository,build_id,run_id)
);
CREATE TABLE agent_runtime_versions (
 id UUID PRIMARY KEY, runtime_id UUID NOT NULL, version TEXT NOT NULL,
 adapter_type TEXT NOT NULL, image_digest TEXT, manifest JSONB NOT NULL,
 capabilities JSONB NOT NULL, enabled BOOLEAN NOT NULL DEFAULT false,
 UNIQUE(runtime_id,version)
);
CREATE TABLE mcp_connections (
 id UUID PRIMARY KEY, project_id UUID NOT NULL, name TEXT NOT NULL,
 transport TEXT NOT NULL CHECK(transport IN ('stdio','streamable_http')),
 config_redacted JSONB NOT NULL, secret_ref UUID, enabled BOOLEAN NOT NULL DEFAULT false,
 tool_allowlist JSONB NOT NULL DEFAULT '[]', UNIQUE(project_id,name)
);
```

事务：发布版本与引用解析原子提交；任务创建、快照、Outbox 同事务；调度锁定资源行后更新租约；队列领取 SKIP LOCKED + lease，执行幂等，超时重试前对账实际 Runner 状态。Fencing token 按分片或资源所有权单调递增。资源释放必须确认已停流或本地 TTL 已过且缓冲期结束。

## 12. REST API 与内部工具接口

统一 `/api/v1`，JSON/OpenAPI，OIDC/JWT 或服务账号；项目级授权，分页 cursor/limit，UTC，异步操作 202；Idempotency-Key + payload hash，冲突 409；所有更新版本使用 expected_revision/If-Match。标准响应 `{code,message,request_id,data}`；敏感数据只返回脱敏配置。内部 REST 与 MCP 共用领域服务。

| Method | Path（省略前缀） | 功能 |
|---|---|---|
| GET/POST | /projects, /environments | 查询/创建 |
| GET/PATCH/DELETE | /{resource}/{id} | 详情/草稿元数据/归档；按资源授权 |
| GET/POST | /apis, /common-profiles, /scripts, /datasets, /scenarios, /plans | 列表/创建 |
| GET/POST | /{resource}/{id}/versions | 查询/创建版本 |
| POST | /{resource}-versions/{id}/publish | 发布，校验引用 |
| POST | /apis/import | cURL/OpenAPI/Postman/HAR 导入预览/确认 |
| POST | /datasets/uploads | 上传初始化，限大小 |
| POST | /datasets/uploads/{id}/complete | SHA256/格式校验 |
| GET | /dataset-versions/{id}/preview | 脱敏样例及列信息 |
| POST | /scenarios/{id}/resolve | 展开继承、变量、能力及冲突 |
| POST | /scenario-versions/{id}/compile | 生成原生脚本 |
| POST | /debug-sessions | 单步/链路/脚本低负载调试 |
| GET | /debug-sessions/{id} | 调试结果 |
| POST | /runs/validate, /runs/estimate | 校验/资源估算 |
| POST | /runs | 创建快照、审批或排队 |
| POST | /runs/{id}/start, /stop, /abort | 启动/正常停止/紧急停止（后两项为同一 run 路径下操作） |
| PATCH | /runs/{id}/workload | 在线调压 |
| GET | /runs/{id}, /runs | 详情/历史 |
| GET | /runs/{id}/shards, /events, /artifacts | 分片/事件/产物（均为 run 子路径） |
| GET | /runs/{id}/metrics, /logs, /samples, /stream | 指标/日志/采样/SSE |
| GET | /platform/metrics, /platform/logs | 平台自身健康数据 |
| GET/POST | /baselines, /baseline-policies | 基线与规则 |
| POST | /baselines/{id}/versions | 审核晋升 |
| POST | /baselines/compare | 指纹及指标比较 |
| POST | /ci/runs | CI 触发 |
| GET | /ci/runs/{id}/gate | 机器可读门禁 |
| GET/POST | /resource-pools, /runners, /engines | 资源管理（Runner 注册使用专用接口） |
| POST | /runners/enrollment-tokens | 短时一次性注册令牌 |
| POST | /runners/{id}/drain | 排空节点 |
| GET/POST | /notification-channels, /notification-channels/{id}/test | 通知渠道管理与连通性测试 |
| GET | /runs/{id}/rule-events, /notifications | 规则事件与通知发送记录 |
| GET/POST | /environments/{id}/probes | 环境内 probe 节点登记 |
| GET/POST | /model-providers, /model-profiles, /agent-runtimes, /skills, /mcp-connections | AI 资产管理 |
| POST | /agent-runtimes/{id}/health, /mcp-connections/{id}/test | 健康检查 |
| GET | /mcp-connections/{id}/tools | 发现工具（不自动授权） |
| POST | /skills/{id}/versions | 导入/发布 Skill |
| POST | /ai/sessions, /ai/workflows | 会话/工作流 |
| GET | /ai/workflows/{id}/stream | 事件流 |
| POST | /ai/workflows/{id}/cancel | 取消 AI（不隐式停止独立压测） |
| POST | /approvals/{id}/decision | 审批 |
| GET | /reports/{id}, /audit-logs | 报告/审计 |

### 12.1 核心请求示例

```json
{
  "project_id":"project-id", "plan_version_id":"plan-version-id",
  "environment_version_id":"sit-version-id", "trigger":"ci",
  "revision_context":{"repository":"trading","branch":"main","commit_sha":"abc123","build_id":"build-42","release_version":"2.1.0"},
  "baseline_policy_version_id":"policy-version-id",
  "placement":{"resource_pool_ids":["k8s-pool","vm-pool"]}
}
```

上例 ID 为说明占位符，生产接口使用 UUID；CI 不能通过自由 overrides 绕过已批准计划。响应 `{run_id,status,approval_id,operation_id}`。调压请求：`{expected_revision:3,changes:[{workload_id:"trade",unit:"transaction_tps",target:900}],reason:"stable window"}`；返回 desired_revision、applied_revision、operation_id，所有必要 Worker ACK 后 APPLIED，部分成功 PARTIAL，禁止隐式重启。

门禁返回示例：

```json
{"run_id":"run-id","status":"COMPLETED","verdict":"FAIL","comparable":true,
 "baseline_version":"baseline-v4","checks":[{"metric":"p99_ms","actual":132,"baseline":110,"relative_change":0.2,"limit":0.1,"pass":false}],
 "data_quality":{"complete":true,"target_achieved":true,"engine_saturated":false}}
```

错误码：INVALID_TEST_SPEC(400)、UNAUTHENTICATED(401)、PERMISSION_DENIED/TARGET_NOT_ALLOWED/APPROVAL_REQUIRED(403)、NOT_FOUND(404)、STATE/REVISION/IDEMPOTENCY_CONFLICT(409)、ENGINE_CAPABILITY_UNSUPPORTED/SCRIPT_VALIDATION_FAILED/DATASET_EXHAUSTED(422)、QUOTA_EXCEEDED(429)、RUNNER_UNAVAILABLE/INSUFFICIENT_RESOURCES(503)。CI 门禁 FAIL 不等于 HTTP 500。

### 12.2 内部工具及可选 MCP Server

| 工具 | 输入要点 | 权限 |
|---|---|---|
| search_assets, get_api_version, get_profile_version | project, query/version | read |
| get_engine_capabilities | profile_id | read |
| resolve_scenario | version, environment | read |
| create_api_draft, create_script_draft, create_scenario_draft | project, spec | write |
| validate_script, compile_scenario | version | write |
| run_debug, run_smoke_test | version, target, bounded load | execute/policy |
| estimate_resources, prepare_load_test | plan, environment | read/prepare |
| start_load_test | approved run_id | approved execute |
| get_run_status, get_run_metrics, query_run_logs | run, time range, limits | read |
| adjust_workload | run, revision, changes, reason | policy restricted |
| stop_load_test | run, mode | execute |
| compare_baseline, get_gate_result | run, baseline version | read |
| generate_report | run, evidence refs | write |
| list_skills, list_agent_runtimes, list_mcp_tools | project | read |

JSON Schema 示例：

```json
{"name":"adjust_workload","inputSchema":{"type":"object","additionalProperties":false,
 "required":["run_id","expected_revision","workload_id","unit","target","reason"],
 "properties":{"run_id":{"type":"string"},"workload_id":{"type":"string"},
 "expected_revision":{"type":"integer","minimum":0},"unit":{"enum":["request_rps","transaction_tps","vu","connections","messages_per_second"]},
 "target":{"type":"number","minimum":0},"reason":{"type":"string","minLength":5}}}}
```

MCP Server 使用兼容版本的 Streamable HTTP，默认不监听对外端口；启用需管理员、认证、项目 scope、工具 allowlist。工具不接受任意 SQL/命令/URL；启动只接受已审批任务 ID；所有写操作幂等并记录操作者/AI 会话。MCP Client 管理与 Server 开关独立；外部 MCP 结果是非可信数据，不可直接升级权限。无 SUT 监控、Trace 工具。

## 13. Runner gRPC 协议

```protobuf
syntax = "proto3";
package performance.runner.v1;
service RunnerGateway {
 rpc Register(RegisterRequest) returns (RegisterResponse);
 rpc Connect(stream RunnerEvent) returns (stream RunnerCommand);
}
message RegisterRequest { string node_id=1; string node_name=2; string agent_version=3; string resource_pool_id=4; map<string,string> labels=5; string role=6; } // role: load | probe
message RegisterResponse { string runner_id=1; int32 heartbeat_interval_seconds=2; int32 lease_ttl_seconds=3; }
message RunnerCommand {
 string command_id=1; string run_id=2; string shard_id=3; int64 revision=4; int64 fencing_token=5; int64 expires_at_ms=6;
 oneof command { PrepareTask prepare=10; StartTask start=11; UpdateWorkload update=12; StopTask stop=13; RenewLease renew=14; }
}
message PrepareTask { string image_digest=1; string artifact_ref=2; string execution_spec_json=3; }
message StartTask { int64 start_at_ms=1; }
message UpdateWorkload { string workload_id=1; string unit=2; double target=3; }
message StopTask { bool graceful=1; int32 grace_period_seconds=2; }
message RenewLease { int64 lease_expires_at_ms=1; }
message RunnerEvent {
 string event_id=1; string runner_id=2; string run_id=3; string shard_id=4; int64 timestamp_ms=5;
 oneof event { Heartbeat heartbeat=10; CommandAck ack=11; TaskState state=12; }
}
message Heartbeat { double cpu_usage=1; int64 memory_used_bytes=2; int64 fd_used=3; int64 active_connections=4; }
message CommandAck { string command_id=1; bool accepted=2; int64 applied_revision=3; string error_code=4; }
message TaskState { string status=1; int32 exit_code=2; string message=3; }
```

Runner 主动双向流，心跳 5s；租约 TTL 按部署 Profile 配置，Local 和 CI 为 15s，长稳测试（P11）及正式环境不低于 60s；补充枚举、结构化错误、重连对账、消息限制、证书轮换。Command ID 幂等、Revision 顺序、Fencing Token 防旧租约、ACK、Retry、Reconcile；正常停止 ≤5s，网络分区按本地租约保障。


V1.1 补充：UpdateWorkload 使用显式 unit + workload_id，支持 VU/RPS/TPS/connections/messages/s，不能只使用 target_tps；增加 telemetry 独立流或 HTTPS 批量接收接口、spool watermark、batch ACK、schema version、资源能力及引擎健康。控制流与遥测流独立，遥测拥塞不能延误停止指令。注册只允许 role=load 或 role=probe 的 Runner；probe 节点只上报被测主机指标，调度器不向其下发发流任务。上述 proto 为草案，实际编译前需补齐新字段和兼容性测试。

## 14. 独立部署、运维与安全

| 规格 | 控制面 | 存储 | 执行资源 | 建议初始配置（非承诺） |
|---|---|---|---|---|
| Lite | Compose 单机，3 个容器：平台单进程（API/Scheduler/Gateway/Ingest/Web）、PG、CH；AI 按需 | PG+CH+本地卷 | 本地 Runner（Native），小负载 | 4–8C/8–16GiB |
| Standard | Compose/VM，多进程 | PG+CH+本地卷，备份 | 远程 VM/物理机/K8s Runner | 8C/16–32GiB 起 |
| Enterprise | Helm/K8s、控制面 HA | PG HA、CH 集群（需验证）、共享文件或 S3 | 混合资源池 | 依据 POC 定容 |

部署包含 Web/API、scheduler、gateway、telemetry ingest、PG、CH、Runner、已批准引擎镜像；Lite 和 Standard 把前五项合并为一个平台进程，Enterprise 再按进程拆分；AI runtime 及模型可选。Lite/Standard 可无 Kubernetes，无 LLM、无外部 MCP、无公网运行传统功能。运行时依赖限定为容器运行时、PostgreSQL、ClickHouse、k6，Locust 随完整版按需启用（ADR 31）。每个里程碑在全新机器上按安装文档完成安装、快速压测和报告，作为 P25 的滚动验收。完全离线 AI 需要预置本地模型及算力；CI 为可选调用。Enterprise 本地存储不能假定跨 Pod 共享，必须配置共享持久卷或对象存储；所有副本读取相同 artifact digest。

目录：deploy/compose/{lite,standard}.yaml、deploy/helm、deploy/agent/{linux-amd64,linux-arm64}、offline/manifest、scripts/{install,backup,restore,upgrade,health-check}。安装流程：准备镜像→配置域名/TLS/管理员→初始化 PG/CH→启动健康检查→生成 Runner 一次性 token→Runner 主动连接 mTLS→校验引擎→运行 Smoke。外部只暴露 HTTPS Web/API 和受控 Runner Gateway，PG/CH 内网隔离；端口及证书由部署配置统一管理。离线镜像清单含 SHA/digest、许可证及 SBOM。备份 PG、CH 必要数据、artifact、密钥主密钥分别加密保管；恢复时验证一致快照、报告关联、旧租约失效。升级顺序：排空任务→备份→迁移→服务升级→Runner 灰度→健康测试；失败按兼容性及备份恢复，不宣称所有数据库迁移可无损回滚。

安全：DEV/SIT 低负载可预授权；UAT/PRE 中高负载需审批；PRO 默认禁用。白名单解析 DNS 后校验目标 IP/port，重定向再次校验，防 DNS rebinding、SSRF；禁止云元数据地址、任意扫描目标、未经批准公网。Runner 容器非 root、只读根、限制网络/CPU/RAM/FD、无 Docker socket 给脚本；控制器持有硬负载、时长、建连配额和本地 TTL。脚本、Skills、MCP、Runtime 按签名/哈希、来源、权限审查；AI 输出不可信，所有工具重新鉴权。密钥加密存储、版本轮换、日志/报告脱敏、禁止明文上传云模型。RBAC、服务账号最小 scope、审计不可随意删除，项目级隔离。

非功能建议：API 普通查询 P95≤500ms（约定负载）；正常控制链路紧急停流≤5s；失联按 Profile 的 TTL（15–60s）加终止余量；指标可见 P95≤5s；近期日志查询 P95≤2s（约定数据量）；RPO≤5min/RTO≤30min 为 Enterprise 目标，Lite 不承诺 HA。保留期限：正式环境原始指标 90d，分钟汇总 1y，日志 30d；本地开发指标 7d、日志 3–7d，AI 90–180d，审计≥180d，已发布资产/报告/基线长期；按磁盘配额和合规调整。

## 15. POC 实施与验收

本章保留全部原 POC 项，执行阶段按第20章拆分为 Mac Local 与 Linux Scale，以下 8C/16GiB、10万连接及扩展效率均属于 Linux Scale 规划。POC 首先验证真实 HTTP 业务场景，不先建设完整 UI。Mock SUT 与真实授权 SIT 分别报告，严禁把 mock 上限当真实服务容量。相同硬件、TLS、连接复用、payload、断言、负载模型、预热及采样；每个基准至少 3 次。单 Worker 初始 8C/16GiB，分布式 1/2/4/8/15 Worker，另备用；按实际结果修订。

| 编号 | 验证 | 验收 |
|---|---|---|
| P01 | k6/Locust HTTP 单机基准 | 1000/5000/10000 RPS 阶梯，CPU/RSS/dropped/RT 实测 |
| P02 | 快速 URL/cURL | ≤60s 配置，正确请求/断言 |
| P03 | 公共配置继承 | Header 大小写、删除、覆盖、签名顺序、超时、版本锁定 |
| P04 | 账号/参数文件 | CSV/JSONL、join、随机/顺序、分片无重复、耗尽可控 |
| P05 | 链式业务 | 登录 token→下单→查询→撤单，失败处理正确 |
| P06 | 多 API 并发、漏斗 | 独立 RPS 与事务 TPS 区分；漏斗统计符合概率置信范围 |
| P07 | 负载控制 | 固定/阶梯/突发，稳态偏差≤5%，调压 revision/ACK |
| P08 | WS 单机 | 1k/5k/10k，FD、RSS、TLS、心跳、重连 |
| P09 | WS 集群 | 1万/5万/7.5万/10万有效连接；60min 稳态，≥99.5% |
| P10 | WS 独立 TPS | 固定连接改变消息速率，固定速率改变连接，20s 心跳加 jitter |
| P11 | 24h 长稳 | 10万连接及约定业务负载，资源无异常持续增长 |
| P12 | gRPC | Unary/Streaming 实际请求与统计，能力声明正确 |
| P13 | Kafka | Producer/Consumer、ACK、消息关联、超时 |
| P14 | Hybrid | 同类 Worker 扩展效率≥80% 为 Scale 门槛；K8s+VM/物理机统一调度随 K8s 执行模式（P1）验收 |
| P15 | 故障保护 | Worker/Gateway/Scheduler 重启、分区、租约、无重复发流 |
| P16 | 停止 | 正常≤5s；失联按 TTL 上限，本地强制停止 |
| P17 | ClickHouse | 批量入库、去重、乱序、watermark、TTL、过载保护 |
| P18 | 指标准确 | 已知计数误差≤0.1%；每个冻结 SLO 阈值处的样本比例与原始样本一致；P50/P95/P99 的报告区间覆盖最近秩真值且相对宽度≤5%（加向上取整带来的至多 1 微秒） |
| P19 | 平台内置监控 | 不依赖外部监控，API/Runner/日志可查询，无 SUT 采集 |
| P20 | CI 门禁 | 重复提交幂等、版本绑定、可比/不可比、FAIL/INCONCLUSIVE |
| P21 | AI HTTP 生成 | 评估集先于实现冻结并入库，覆盖鉴权、参数化、链路和断言；首次校验通过率目标≥90%；人工采纳率记录实测值，不作为硬门槛 |
| P22 | AI 全闭环 | 生成→修复→审批→执行→报告，模型故障不影响运行 |
| P23 | Agent Runtime | 对选定的 1 个第三方 Runtime 测试启动、流式事件、取消、权限；未过则不启用执行 |
| P24 | Skills/MCP | 安装、版本、工具发现、白名单、停用、审计，Server 默认关闭 |
| P25 | 独立部署 | Lite 3 个容器在全新机器完成安装、快速压测和报告，全程无外部监控、模型、CI；Helm/混合节点、离线安装 |
| P26 | 安全 | 越权、非法目标、超配额、恶意脚本、密钥泄漏、提示注入防护 |
| P27 | 报告可信度 | 缺样/资源饱和/目标未达标不得给出误导性 PASS |
| P28 | 备份恢复 | 资产、基线、报告和配置一致恢复 |
| P29 | probe 与运行期规则 | probe 采样开销不超过被测主机 CPU 的 1%；规则连续 N 个窗口越限后在 5s 内停流并记录事件；通知发送结果可查询，通知失败不影响停流 |

WS 阶段：1k 5min、5k 10min、10k 15min、25k 20min、50k/75k 各 30min、100k 60min、100k 24h；各阶段检查实际 ready 连接、心跳、消息丢失及资源余量。HTTP 业务目标 TPS 需用真实接口能力校准，10k 仅专项建议；压测客户端不饱和时才推断 SUT 容量。安全阈值一旦触发停止升压或停流。

POC 结果模板：case_id、engine/image、hardware、network、script_hash、dataset_hash、load_spec、actual_rps/tps/connections、P95/P99、success/error/dropped、CPU/RSS/FD、telemetry completeness、pass/fail、artifact、limitations。所有待测项不得预填实测值。硬门槛分两级（ADR 21）：基础版发布要求指标正确（P18）、安全控制（P16、P26）、HTTP 核心功能（P02–P07）和独立部署（P25 的 Compose 部分）；Scale 认证和完整版发布另需 10 万有效连接（P09、P11）、独立调压（P07、P10）和 WS 集群（P08–P10）。第三方 Runtime 未通过仅禁用该适配器，不阻塞传统平台。

## 16. 工程结构与实施路线

```text
ai-performance-platform/
  apps/web/                 # PTS 风格 Vue UI
  apps/platform/            # FastAPI 领域模块、API、ORM、迁移
  apps/scheduler/           # 同仓独立进程
  apps/agent-gateway/
  apps/telemetry-ingest/
  apps/ai-worker/
  runner/                   # Go Runner，非 SUT Monitor
  engines/{k6,locust}/      # adapter/compiler/sdk/images
  packages/{test-spec,metrics-schema,platform-client}/
  ai/{runtime-adapters,skills,mcp-client,tool-registry}/
  proto/runner/v1/
  deploy/{compose,helm,agent,offline}/
  poc/{mock-services,benchmark,results}/
  tests/{unit,integration,contract,e2e,ai-evaluation}/
  docs/{PRD,architecture,database,api,security,poc,adr}/
```

建议 4 周 POC + 8 周基础版 + 6 周完整产品版（总 18 周，4–6 人且环境已准备的初步估算，不是承诺）。基础版范围按 ADR 20–23 收缩后的 P0 计算；若滚动重估超出预期，基础版以 W5–8 的 HTTP 最小闭环为首发范围，其余 P0 顺延，不压缩 POC 和验收。

| 周期 | 交付 | 出口条件 |
|---|---|---|
| W1–2 | Mac Local：HTTP 引擎、公共资产/参数编译、CH、Runner | P02–07 功能、指标契约；k6 在本机 100–500 RPS 的实测稳态偏差≤5% 且 dropped 为 0（P07 本机档），P18 指标精度通过；P01 正式容量移至 Scale |
| W3–4 | Linux Scale 首轮 WS/故障；在线调压机制 POC；本机第三方 Runtime 选型 POC（最多 1 个） | 10万连接、独立控制、技术 Go/No-Go（环境未就绪则顺延） |
| W5–8 | API/权限、资产、场景编辑、调试、调度、Compose（Lite 3 个容器） | HTTP 核心端到端；Lite 在全新机器完成安装到报告 |
| W9–12 | 暂停/恢复/VU 调整、运行期规则与通知、被测端 probe、报告、CI 基线、WS 功能回归、模型网关与草稿生成 | 基础版验收（收缩后的 P0） |
| W13–16 | gRPC/Kafka、Locust 原生脚本、RPS/TPS 在线调压、K8s 执行与 Hybrid、Helm/离线包、AI 全闭环、Skills/MCP、第三方 Runtime | 完整功能验收 |
| W17–18 | Helm/离线/恢复、长稳、安全及用户体验 | 发布评审 |

顺序约束：W1–2 出口取得本机负载实测和指标精度证据之前，暂停新增租约、故障注入等控制面子切片和资产草稿类子切片；取得后先在一台 Linux 主机完成 S03 单机 WS 密度测试，再展开 W5 之后的产品化开发。正式 Runner 代码位于顶层 `runner/`，`poc/` 目录不承载正式执行路径；浏览器验收页面必须基于 `apps/web` 的 Vue 实现，不以服务端临时页面代替。

角色：技术负责人/测试架构、后端、Go/引擎、AI、前端、QA/SRE，可兼任。先引擎与数据契约、再产品开发；可视化与原生模式共用执行接口。验收以功能矩阵、POC 原始结果、测试记录为准。发布前补齐完整 OpenAPI/JSON Schema/Proto/Alembic、自动化测试与可运行工程，本文件为设计规格，不是这些机器可执行交付物本身。

## 17. 风险与待验证决策

| 风险 | 措施 |
|---|---|
| k6 在线任意 RPS 不原生支持 | 基础版只承诺暂停/恢复/停止与 VU 调整（ADR 23）；到达率在线调整经 W3–4 POC 后开放，能力声明不静默降级 |
| WS 连接密度不足 | 实测每节点连接密度，独立网络，必要时重新评审专用 Go Runner |
| ClickHouse 数据量及重传重复 | 聚合、批写、逻辑键去重、限额、TTL、基线持久化 |
| 公共配置/参数泄漏 | SecretRef、脱敏、不可变版本、作用域校验 |
| 漏斗与 RPS 定义冲突 | 区分事务和请求到达率，编译前校验 |
| CI 结果环境漂移 | 可比指纹、重复运行、不可比 INCONCLUSIVE |
| 第三方 Agent 能力和许可变化 | 固定版本、适配器契约、权限隔离、许可审查 |
| 不监控 SUT 导致根因证据不足 | 明确客户端诊断边界，报告提供复测建议，不虚构内部根因 |
| 单机控制面磁盘/资源不足 | 配额、备份、容量预估、遥测和执行隔离 |
| 固定桶过宽导致门禁不可判定 | 对数桶与 SLO 阈值精确计数，跨限判 INCONCLUSIVE（ADR 24） |
| 控制面子切片先于发流能力验证 | W1–2 出口必须取得本机负载实测和指标精度证据（第 16 章顺序约束） |
| K8s 执行模式缺少停流保障 | 只允许 Runner Pod 形态，本地租约终止引擎并设 Job 时长上限（ADR 25） |
| probe 采集干扰被测主机 | 只采主机级指标，固定 5 秒采样，限制自身 CPU 和内存，开销在 P29 实测 |
| 通知渠道不可用 | 发送结果落库可查，失败重试有上限；通知失败不影响停流和报告 |
| 基础版不含 Locust | 需要 Python SDK 的场景明确告知顺延到完整版，不静默降级 |
| Lite 合并为单进程后的资源争抢 | 进程内按角色限制并发和队列，遥测写入与 API 隔离；在 P25 和 MAC02 实测 |

## 18. 参考资料与调研边界

- 阿里云 PTS 3.0 参数体系：https://www.alibabacloud.com/help/en/pts/performance-test-pts-3-0/user-guide/parameters/
- PTS 文件参数：https://www.alibabacloud.com/help/en/pts/performance-test-pts-3-0/user-guide/parameter-file
- PTS 多文件读取：https://www.alibabacloud.com/help/en/pts/performance-test-pts-3-0/support/ways-for-pts-to-read-multi-file-parameters-in-concurrent-and-rps-modes
- PTS 负载模式：https://www.alibabacloud.com/help/en/pts/performance-test-pts-3-0/user-guide/pressure-model
- PTS 调速 API：https://www.alibabacloud.com/help/en/pts/performance-test-pts-3-0/developer-reference/api-pts-2020-10-20-adjustptsscenespeed
- nGrinder：https://github.com/naver/ngrinder
- k6 Executors：https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/
- Locust：https://github.com/locustio/locust
- ClickHouse 可观测性接入：https://github.com/ClickHouse/clickhouse-docs/blob/main/docs/use-cases/observability/build-your-own/integrating-opentelemetry.md （本项目只采用 metrics/logs，不采用 traces）
- Hermes Agent：https://github.com/NousResearch/hermes-agent/blob/main/website/docs/index.mdx
- oh-my-pi Skills：https://github.com/can1357/oh-my-pi/blob/main/docs/skills.md
- Claude Code FAQ：https://support.claude.com/en/articles/14554922-claude-code-user-faq
- DSH 相关候选：https://github.com/agi-fans/oh-my-dsh （名称对应关系待确认）
- MCP：https://modelcontextprotocol.io/
- nGrinder 控制器配置：https://github.com/naver/ngrinder/wiki/Controller-Configuration-Guide （仓库已于 2025-09-24 归档）
- 阿里云 PTS 2.0 压力模型：https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/stress-model
- 阿里云 PTS 2.0 调速：https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/speed-regulation
- 阿里云 PTS 2.0 SLA：https://help.aliyun.com/zh/pts/performance-test-pts-2-0/user-guide/configure-slas
- 阿里云 PTS 2.0 与 3.0 版本差异：https://help.aliyun.com/zh/pts/product-overview/differences-and-compatibility-between-versions-2-0-and-3-0
- 阿里云 PTS 3.0 功能特性：https://help.aliyun.com/zh/pts/performance-test-pts-3-0/product-overview/pts-features
- 竞品调研与差距对比：[competitor-benchmark_2026-12-15.md](docs/reviews/competitor-benchmark_2026-12-15.md)

已读取原 V1.0 Markdown 并保留适用的引擎、调度、WS 和通信设计；依据公开资料修订 PTS 参数/负载及 AI 生态参考。未登录 PTS 商业控制台、未逐文件审查第三方 Agent、未部署引擎/ClickHouse、未实测十万连接、未执行 SQL/Proto/DSL。所有接口及 DDL 是待实现的设计草案，具体组件版本及许可须 POC/评审锁定。上述为 V1.1 调研历史边界；本次 V1.2 已读取并继承其完整内容，原 V1.0/V1.1 保留。


## 19. Mac 本地开发与工程规范（V1.2 新增）

### 19.1 目标环境及验收边界

已确认主研发设备：MacBook Pro Apple M4，10 核（4P+6E），16 GB 统一内存，241 GiB 可用磁盘，macOS 26.1 (25B78)，arm64。采用原生应用 + Linux ARM64 容器基础设施。OrbStack 优先、Docker Desktop/Colima 兼容；不要求本地 K8s，不强制安装本地 LLM。所有引擎、组件和 Agent 版本在 POC 后写入锁文件；不依赖浮动 latest。

本机可以完成产品开发、协议功能、UI/API/CI 门禁和分布式控制逻辑验证，但本地多个 Runner 共享物理资源，不用于证明横向扩展效率或生产性能基线。Linux Scale POC 是正式容量验收的独立硬门槛，不因本机资源限制而取消。未经授权不得向公网或生产目标发流。

| Profile | 组成 | 整机内存预算（经验值） | 用途 |
|---|---|---:|---|
| dev-core | 原生 Web/API/Scheduler/Gateway/Ingest、PG/CH、单 Runner、HTTP Mock | 10–12 GB | 每日开发 |
| dev-ai | core + 一个 AI runtime，云端模型 | 11–13 GB | Copilot/Skills/MCP |
| dev-protocol | core + 按需 WS/gRPC Mock 或 Kafka | 12–14 GB | 协议适配 |
| dev-distributed | core + 2–3 个逻辑 Runner（含原生） | 12–15 GB | 调度与恢复 |
| local-lite | 完整 Compose 单机，不启动原生重复组件 | 10–14 GB | 安装验收 |
| local-k8s | kind/k3d/运行时自带 K8s，关闭非必要开发服务 | 实测后定额 | K8s 执行契约 |
| production | Linux VM/K8s/物理机 | 独立定容 | 正式性能 |

上述 Profile 是互斥的推荐运行组合，不是把所有服务相加。AI runtime、Kafka、额外 Runner、K8s 逐项开启。容器 Profile 仅是组件选择；切换时显式停止前一个组合的可选服务。所有数字为建议预算，不是实际硬件测量。macOS 内存压缩/缓存/共享内存会影响 RSS 解释，应看系统 memory pressure、swap 增量和实际任务稳定性。

### 19.2 资源与数据保护

| 资源 | 起始配置 |
|---|---|
| Linux VM 总预算 | 4–6 GiB、约 6 个逻辑 CPU（运行时允许时设置）；不是固定性能核绑定 |
| PostgreSQL | 768 MiB 容器上限；shared_buffers 128MB、work_mem 4MB、max_connections 40；应用小连接池 |
| ClickHouse | 2 GiB 容器上限；单查询 512 MiB、max_threads=2；服务器内存目标约 1.5 GiB，按 merge 实测调优 |
| Kafka | 1.5 GiB 容器上限、JVM heap 512 MiB，单 broker，仅专项启用 |
| Mock | 256 MiB 起，负载不足时单独调整，不把 Mock 瓶颈误判成引擎上限 |
| 本地容器 Runner | 每个 768 MiB/1 CPU 起，默认最多 2 个容器 Runner；原生 Runner 同时最多 1 个低负载任务 |
| AI worker | 单并发 runtime；模型默认云端；本地模型单独运行，不与规模测试并行 |
| 磁盘 | 80 GiB 项目预算（源码/依赖15、镜像25、CH20、PG/Kafka10、产物10），剩余空间预警 40 GiB、低于 20 GiB 拒绝新任务 |
| 本地遥测 | 1s 聚合，1–3s 批传，成功日志默认 0.1–1%，错误限额；指标 TTL 7d、日志 3–7d，报告/基线长期 |
| 本地安全配额 | 初始每 run 500 RPS、1000 WS、30min，整个物理宿主共享配额；更高探索负载显式授权，绝不覆盖目标环境安全上限 |

本地内存保护：持续黄色内存压力或容器使用达到预算 80% 暂停升压；红色压力、OOM、磁盘低水位或持续遥测积压停止相关任务并标记 INCONCLUSIVE。Mac 原生系统压力由 OS 适配器采集；容器只看到 VM/自身指标，不能据此推断整机尚有余量。原生进程 RSS 限额采用采样和终止保护（不是 Linux cgroup 的强隔离）；不可信脚本必须放受限 Linux 容器。建议给所有本地 Runner 设置相同 physical_host_id，在调度事务中同时检查节点和宿主预算，避免容器虚报独立硬件。磁盘清理仅针对平台拥有的过期数据、缓存和已结束任务 spool，不默认执行 docker system prune 或删除数据库卷。

### 19.3 开发工具及安装顺序

假设已安装 Homebrew，选择一个容器运行时。示例安装命令（研发工程尚待实现，不是已部署状态）：

```bash
brew install git go uv node pnpm k6
brew install --cask orbstack
# 可选，仅 Kafka 扩展或 K8s 验证时安装
brew install xk6 kubectl helm kind
uname -m
sw_vers
docker version
docker compose version
go version
uv --version
node --version
pnpm --version
k6 version
```

建议锁定 Python 3.12、Node 22 LTS 兼容线以及 Go 工具链的实际维护版本（实施时确认版本支持期及依赖兼容性）；使用 `.python-version`、`uv.lock`、`packageManager`、`pnpm-lock.yaml`、`go.mod/go.sum`、`engines/extensions.lock`、`deploy/images.lock`。Homebrew 安装仅用于引导，不替代项目锁定。安装阶段可联网，离线交付需预置依赖及镜像。

### 19.4 本地工程目录（扩展第 16 章）

```text
ai-performance-platform/
  Makefile
  .env.example
  .gitignore
  apps/web/                    # pnpm + Vite
  apps/platform/               # Python API、domain、Alembic
  apps/scheduler/              # Python worker entrypoint
  apps/agent-gateway/          # gRPC control
  apps/telemetry-ingest/       # 独立有界批写
  apps/ai-worker/              # 按需工作流
  runner/cmd/runner/
  runner/internal/executor/{native,container,kubernetes}/
  runner/internal/system/{collector_darwin.go,collector_linux.go}/
  runner/configs/{local-native,local-container,production}.yaml
  engines/k6/{Dockerfile,extensions.lock,sdk,adapter,compiler}/
  engines/locust/{Dockerfile,uv.lock,sdk,adapter}/
  packages/{test-spec,metrics-schema,platform-client}/
  ai/{runtime-adapters,skills,mcp-client,tool-registry}/
  proto/runner/v1/
  deploy/local/{compose.infra.yaml,compose.lite.yaml,.env.example}/
  deploy/local/clickhouse/{config.d,users.d,init}/
  deploy/local/postgres/init/
  deploy/helm/
  deploy/agent/
  deploy/offline/
  deploy/images.lock
  poc/mock-services/{http,websocket,grpc,kafka}/
  poc/{local,scale,benchmark,results}/
  scripts/{bootstrap,dev-start,dev-stop,health-check,register-runner,backup,restore,build-multiarch}.sh
  tests/{unit,integration,contract,e2e,ai-evaluation}/
  docs/{PRD,architecture,database,api,security,poc,adr}/
  .local/                      # gitignore: pid, cert, artifact, spool, logs
```

### 19.5 Compose 基础设施与按需服务契约

以下是拟实现的 `deploy/local/compose.infra.yaml` 模板。镜像变量必须由经验证的 `images.lock` 或 `.env` 提供；Kafka 示例使用支持 KRaft 的 Apache Kafka 镜像，须实际检查 ARM64 manifest 和对应版本环境变量。示例不是已经可运行的完整工程；Mock/Runner/AI 镜像需先构建。端口默认仅绑定 loopback；容器访问原生 Gateway 时按 19.6 配置。密码从本地不入 Git 的 env 注入，正式部署使用 secret 文件或密钥服务。

```yaml
name: perf-local
services:
  postgres:
    image: ${POSTGRES_IMAGE:?pin ARM64-compatible image}
    environment:
      POSTGRES_DB: performance
      POSTGRES_USER: performance
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?required}
    command: [postgres, -c, shared_buffers=128MB, -c, work_mem=4MB, -c, max_connections=40]
    ports: ['127.0.0.1:5432:5432']
    volumes: [pgdata:/var/lib/postgresql/data]
    mem_limit: 768m
    cpus: 1.0
    healthcheck:
      test: [CMD-SHELL, 'pg_isready -U performance -d performance']
      interval: 5s
      timeout: 3s
      retries: 20
  clickhouse:
    image: ${CLICKHOUSE_IMAGE:?pin ARM64-compatible image}
    environment:
      CLICKHOUSE_DB: performance
      CLICKHOUSE_USER: performance
      CLICKHOUSE_PASSWORD: ${CLICKHOUSE_PASSWORD:?required}
      CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT: '1'
    ports: ['127.0.0.1:8123:8123', '127.0.0.1:9000:9000']
    volumes:
      - chdata:/var/lib/clickhouse
      - ./clickhouse/config.d:/etc/clickhouse-server/config.d:ro
      - ./clickhouse/users.d:/etc/clickhouse-server/users.d:ro
    mem_limit: 2g
    cpus: 2.0
    ulimits:
      nofile: {soft: 65536, hard: 65536}
    healthcheck:
      test: [CMD-SHELL, 'clickhouse-client --user "$$CLICKHOUSE_USER" --password "$$CLICKHOUSE_PASSWORD" --query "SELECT 1"']
      interval: 10s
      timeout: 5s
      retries: 20
  mock:
    image: ${MOCK_IMAGE:-perf-mock:dev}
    profiles: [mock]
    ports: ['127.0.0.1:18080:8080', '127.0.0.1:15051:50051']
    mem_limit: 256m
    cpus: 1.0
  kafka:
    image: ${KAFKA_IMAGE:-perf-kafka:dev}
    profiles: [kafka]
    environment:
      KAFKA_NODE_ID: '1'
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_LISTENERS: INTERNAL://:29092,HOST://:9092,CONTROLLER://:29093
      KAFKA_ADVERTISED_LISTENERS: INTERNAL://kafka:29092,HOST://localhost:9092
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: INTERNAL:PLAINTEXT,HOST:PLAINTEXT,CONTROLLER:PLAINTEXT
      KAFKA_INTER_BROKER_LISTENER_NAME: INTERNAL
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@kafka:29093
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: '1'
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: '1'
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: '1'
      KAFKA_HEAP_OPTS: -Xms256m -Xmx512m
      KAFKA_LOG_DIRS: /var/lib/kafka/data
    ports: ['127.0.0.1:9092:9092']
    volumes: [kafkadata:/var/lib/kafka/data]
    mem_limit: 1536m
    cpus: 1.0
  runner:
    image: ${RUNNER_IMAGE:-perf-runner:dev}
    profiles: [distributed]
    environment:
      GATEWAY_ADDRESS: ${LOCAL_GATEWAY_ADDRESS:-host.docker.internal:7443}
      PHYSICAL_HOST_ID: mac-local
      EXECUTOR_MODE: native
    # 每个副本须独立注册、独立 node ID/证书/工作目录；禁止共享固定 container_name
    mem_limit: 768m
    cpus: 1.0
  ai-runtime:
    image: ${AI_RUNTIME_IMAGE:-perf-ai:dev}
    profiles: [ai]
    mem_limit: 1g
    cpus: 1.0
volumes:
  pgdata:
  chdata:
  kafkadata:
```

容器 Runner 示例在受限 Linux 容器内部启动预装引擎进程，用于多 Runner 模拟；不是 Docker executor 的实现。Docker executor 由独立受信任 launcher 管理容器，禁止把宿主 Docker socket 传给脚本或 Agent。正式 Lite Compose 包含平台单进程（API/Scheduler/Gateway/Ingest/Web）、PostgreSQL、ClickHouse 三个常驻容器和一次性初始化 job（ADR 31），容器间使用 service DNS；依赖健康检查及迁移成功后才能接收任务。Lite 与 infra 不同时启动（端口冲突、数据库卷隔离）。Kafka 本地 PLAINTEXT 仅限开发网络；正式环境 TLS/SASL、ACL、topic 配额。

ClickHouse 配置示例，文件 `config.d/local.xml`：

```xml
<clickhouse>
  <max_server_memory_usage>1610612736</max_server_memory_usage>
</clickhouse>
```

`users.d/local.xml`（需将实际创建的用户绑定到 local profile，并用目标镜像验证）：

```xml
<clickhouse>
  <profiles>
    <local>
      <max_memory_usage>536870912</max_memory_usage>
      <max_threads>2</max_threads>
      <max_execution_time>15</max_execution_time>
    </local>
  </profiles>
</clickhouse>
```

内存上限不能保证 ClickHouse 不会 OOM，后台 merge、缓存和跟踪之外的内存仍须观察。使用专用 ingest/query 用户、并发限额、每批 ACK/重试；不盲目下调后台线程池导致 merge 饥饿。PG 应用连接池例如 5+5，每进程预算总和不超 max_connections 并预留管理连接。开发 TTL 由初始化/迁移配置选择，生产默认第 8/14 章保留期限；不得直接把短 TTL 迁移至生产。示例开发 SQL：

```sql
ALTER TABLE perf_metric_1s MODIFY TTL toDateTime(ts) + INTERVAL 7 DAY DELETE;
ALTER TABLE perf_gauge MODIFY TTL toDateTime(ts) + INTERVAL 7 DAY DELETE;
ALTER TABLE perf_log MODIFY TTL toDateTime(ts) + INTERVAL 3 DAY DELETE;
```

### 19.6 网络、端口及启动顺序

| 服务 | 原生开发地址 | 容器内地址/注意 |
|---|---|---|
| Web | localhost:5173 | Lite 统一入口 |
| Platform API | localhost:8000 | platform-api:8000 |
| Runner Gateway | 开发专用绑定:7443 | host.docker.internal:7443 或 gateway:7443 |
| Telemetry Ingest | 开发专用绑定:8081 | host.docker.internal:8081 或 ingest:8081 |
| PostgreSQL | localhost:5432 | postgres:5432 |
| ClickHouse | localhost:8123 | clickhouse:8123 |
| HTTP/WS Mock | localhost:18080 | mock:8080 |
| gRPC Mock | localhost:15051 | mock:50051 |
| Kafka | localhost:9092 | kafka:29092（broker advertised listeners 必须匹配） |
| 本地 LLM | localhost:11434（可选） | 专用受控宿主地址 |

原生 Gateway/Ingest 若只监听 127.0.0.1，容器访问不一定成功。选择容器运行时支持的 host gateway 或专用可达接口，验证 TLS SAN、DNS、端口及防火墙；必要时显式允许本地虚拟网络并启用 mTLS，不将未认证服务暴露给 LAN。所有地址由配置注入。原生 API 使用 loopback；UI 开发代理访问 API，避免宽泛 CORS。

启动顺序：bootstrap 检查工具和空间 → PG/CH health → PG Alembic/CH 幂等迁移 → API/Scheduler/Gateway/Ingest → UI → Runner 一次性注册 token、证书及引擎能力 → Mock → HTTP smoke → 可选 Kafka/AI/其他 Runner。关闭时先停止发流及 drain，再退出 Runner、worker、API，最后停止容器；默认保留数据卷。AI 云端 key 与业务鉴权密钥分离，默认不向云模型传送秘密或未经授权响应正文。

### 19.7 Makefile 统一研发入口

拟实现的 Makefile 契约（脚本、CLI、应用入口需要随项目交付，不应误认为已存在）：

```makefile
SHELL := /bin/bash
COMPOSE := docker compose --env-file deploy/local/.env -f deploy/local/compose.infra.yaml
.PHONY: bootstrap infra-up infra-down dev dev-down mock-up kafka-up distributed-up optional-down ai-up lite-up lite-down test smoke-test poc-local build-multiarch
bootstrap:
	bash scripts/bootstrap.sh
infra-up:
	$(COMPOSE) up -d --wait postgres clickhouse
infra-down:
	$(COMPOSE) --profile '*' down
dev:
	bash scripts/dev-start.sh
dev-down:
	bash scripts/dev-stop.sh
mock-up:
	$(COMPOSE) --profile mock up -d mock
kafka-up:
	$(COMPOSE) --profile kafka up -d kafka
distributed-up:
	$(COMPOSE) --profile distributed up -d --scale runner=2 runner
optional-down:
	$(COMPOSE) --profile '*' stop runner kafka ai-runtime mock
ai-up:
	$(COMPOSE) --profile ai up -d ai-runtime
lite-up:
	bash scripts/lite-up.sh
lite-down:
	bash scripts/lite-down.sh
test:
	bash scripts/test.sh
smoke-test:
	bash scripts/smoke-test.sh
poc-local:
	bash scripts/poc-local.sh
build-multiarch:
	bash scripts/build-multiarch.sh
```

`dev-start.sh` 负责 `uv sync --locked`、PG/CH migration、各 Python 服务入口、`pnpm install --frozen-lockfile`、Vite 和 Go Runner；用 PID 文件管理进程、重复启动检查、健康探针及失败回滚。实现时统一 Python workspace 或独立锁文件，不混用两种依赖管理。参考手工启动（拟定入口）：

```bash
make bootstrap
make infra-up
make dev
make mock-up
make smoke-test
# 按需切换，先停止/清理正在运行的测试任务
make optional-down
make kafka-up
# 或 make distributed-up / make ai-up
make test
make poc-local
make dev-down
make infra-down
# 完整 Lite 部署与原生 dev 分开验收
make lite-up
make lite-down
```

### 19.8 Runner 跨平台执行层及 API/数据模型增量

```go
type Executor interface {
    Prepare(ctx context.Context, spec RunSpec) error
    Start(ctx context.Context, spec RunSpec) error
    Stop(ctx context.Context, runID string, graceful bool) error
    Status(ctx context.Context, runID string) (RunStatus, error)
    UpdateWorkload(ctx context.Context, runID string, revision WorkloadRevision) error
}
```

Native：darwin/Linux 受信任进程，独立工作目录、最小环境变量、进程组终止；Container：Linux 容器，镜像 digest、CPU/RAM/FD 限制、网络白名单、无特权、只读根和受控临时卷；Kubernetes（P1）：仅 Runner Pod 形态，资源 request/limit、专用 service account、network policy、清理 TTL，停流约束见下文。三者统一 revision/lease/fencing/ACK。停止必须覆盖子进程；进程组逃逸不能依靠 Native 模式安全隔离。执行能力声明 `os`, `arch`, `executor_modes`, `engine_profiles`, `resource_metrics_supported`, `physical_host_id`, `certified_capacity`。调度拒绝不兼容模式，禁止悄悄降级。

K8s 停流约束（ADR 25）：引擎进程必须由 Pod 内的监督进程启动并作为其子进程运行，复用 Native 监督模式；监督进程在租约到期时终止引擎并上报停流证据，路径与 Native、Container 一致。Pod 所在 Job 的 activeDeadlineSeconds 取计划最大时长加终止余量，作为控制面失联时的最后防线；NetworkPolicy 只放行白名单目标。不满足上述约束的部署不得声明 K8s 执行能力。

Go 系统采集通过 gopsutil 或 OS 原生接口，Linux 专属 cgroup/proc/namespace 放 build-tag 文件；Darwin 不支持的指标返回 null/unsupported。容器资源和宿主资源区分。PG 增量字段/约束（在 Alembic 中实现）：runner_nodes 增加 physical_host_id、executor_modes、os、arch、supported_metrics；资源租约关联宿主预算，新增 resource_host_budgets 表（host_id、cpu_millicores、memory_bytes、max_active_runs、revision）；执行快照增加 execution_profile、executor_mode、platform_fingerprint、benchmark_scope(local/scale)、environment_fingerprint。所有 Runner 在注册时报告能力，服务端认证宿主归属，不信任任意用户自报的容量。

REST 增量：GET /api/v1/runners/{id}/capabilities、GET /api/v1/resource-pools/{id}/capacity、GET /api/v1/system/health、GET /api/v1/system/storage-usage；创建 run 时校验 requested_executor_mode 与 deployment_profile；内部工具 `estimate_resources` 返回物理宿主余量、架构兼容性及阻塞原因。Runner Register proto 向后兼容追加 os/arch/executor_modes/physical_host_id/supported_metrics，PrepareTask 追加 executor_mode 和 artifact_digest，不能重用已有 field number。Local 基线标记不可与 Scale/Production 自动比较，CI 门禁只引用授权且同环境指纹的基线，环境不匹配返回 INCONCLUSIVE。

### 19.9 四协议 Mock SUT

Mock 仅是研发测试夹具，不是产品被测服务监控功能。优先 Go 实现轻量 HTTP/WS/gRPC 服务；Kafka 使用单 broker + 独立生产/消费夹具。每次运行配置独立 seed/namespace，支持确定性故障及 ground truth 计数，管理接口只绑定开发网络且不参与业务负载。

| 协议 | 核心能力与验证 |
|---|---|
| HTTP | GET/POST、JWT/HMAC/API Key、Header 继承、登录→订单→查询→撤销、漏斗、限流、超时、业务码 |
| WS | Connect/login/subscribe、20s Ping/Pong、推送、断开重连、clientOrderId 事件、重复/乱序/缺失 |
| gRPC | Unary 与 streaming、metadata、deadline、status code、消息计数 |
| Kafka | topic/partition、producer ACK、consumer group、offset、关联 ID、延迟和积压 |

故障参数：固定/分布延迟、错误率、超时、限流、断连、重复和乱序；同 seed 与负载模型可复现概率配置，但并发调度不保证逐事件顺序一致。独立 ground truth 只用于 POC 验证平台客户端统计，不将 SUT 内部指标接入生产产品。Mock 与 Runner 共享宿主时标注竞争，正式 benchmark 使用独立 Mock/SUT 主机。

### 19.10 多架构构建与发布

目标 darwin/arm64（Native 开发）、linux/arm64（Mac 容器/ARM Linux）、linux/amd64（常见生产）；Intel Mac 可选。纯 Go 可交叉编译，CGO 必须使用对应工具链。镜像构建和测试分开：buildx 产出 manifest 不代表所有架构均实测，正式性能数据使用原生 Linux 硬件。

```bash
cd runner
GOOS=darwin GOARCH=arm64 go build -o dist/runner-darwin-arm64 ./cmd/runner
GOOS=linux GOARCH=arm64 go build -o dist/runner-linux-arm64 ./cmd/runner
GOOS=linux GOARCH=amd64 go build -o dist/runner-linux-amd64 ./cmd/runner
# 示例：需已配置 registry 和 buildx builder
cd ..
docker buildx build --platform linux/arm64,linux/amd64 \
  -f runner/Dockerfile -t "$REGISTRY/perf-runner:$VERSION" --push runner
```

k6/xk6 扩展锁定相同核心及扩展版本，Native 与 Linux 镜像分别构建；Locust Python 依赖验证 wheel/源码构建及 gevent 客户端兼容。CI 矩阵至少包含 darwin/arm64 Runner 单测、linux/arm64 和 linux/amd64 容器 smoke，发布镜像 digest、SBOM、签名和离线包。禁止用 AMD64 模拟执行结果代替正式性能。

## 20. 分阶段 POC 与本机专项验收

第 15 章 P01–P28 全部保留；本章将其拆分为 Local 功能门槛与 Linux Scale 容量门槛。Local 先验证架构正确性，Scale 在引擎及数据契约稳定后尽早执行，最迟在正式产品架构定型前完成。Local 不通过不得直接规模化，Scale 未通过不得宣布 10 万连接目标完成。

### 20.1 Mac Local POC

| 阶段 | 验证重点 | 建议负载及出口 |
|---|---|---|
| L01 环境 | ARM64 原生及容器、迁移、健康检查 | PG/CH/API/UI/Runner 启动；无外部监控依赖 |
| L02 HTTP | 两引擎、公共脚本/鉴权/参数、链路、并发和漏斗 | 10–100 RPS 调试，100–500 RPS 稳态，P02–07；精确 ground truth |
| L03 数据面 | 批量、去重、乱序、恢复、TTL、报告 | P17–19、P27；计数误差≤0.1%、SLO 阈值处的样本比例与原始样本一致、分位区间相对宽度≤5%（加至多 1 微秒），指标 P95≤5s |
| L04 协议 | WS/gRPC/Kafka 功能、心跳与调速 | 100–1000 WS、100–1000 msg/s；P10/P12/P13；实际能力声明 |
| L05 调度 | 1 Native + 2 Container 逻辑 Runner，K8s 可另开 | 租约、重连、ACK、宿主共享配额、P15/P16；正常停流≤5s |
| L06 AI | 云端模型、按需第三方 runtime、MCP/Skills、无 AI | P21–24；固定评估集及权限测试；模型异常不影响任务 |
| L07 CI 与部署 | 版本基线、PASS/FAIL/INCONCLUSIVE、Lite、备份 | P20/P25/P26/P28；不误用 Local 基线 |
| L08 探索性 | 资源有余量且显式授权后扩大负载 | 1000–3000 HTTP RPS、2000–5000 WS、30–120min 逐级尝试；不设为本机硬验收门槛 |

本地负载数字仅用于受控 Mock/授权目标的初始试验，不是 Mac 容量承诺；测试时记录实际 CPU/RSS、内存压力、swap 增量、容器限制、温度/热节流可用信息、网络及磁盘。默认安全上限由 19.2 约束，L08 需审批提高配额；每阶段仅在实际负载达标、无数据缺失及资源饱和时继续。硬件保护测试：故意降低容器内存或 spool 配额，确认拒绝/降级/停止、报告 INCONCLUSIVE，不要求故意耗尽整机。

### 20.2 Linux Scale POC

独立 Linux Runner 与控制面、Mock/SIT 分离；固定硬件/镜像/数据/网络/TLS/时间同步。先 1/2/4/8 同规格 Worker，计算同负载模型下最大可持续吞吐或连接数扩展效率 `E_N=C_N/(N*C_1)`，不能混用已饱和 SUT 的结果。每档至少三次；随后依据实测连接密度配置约 15 活跃+1备用的初步方案（第7章），验证混合 K8s/VM/物理机。备用节点不计入发流能力，也不得自动未经授权补压。

| 阶段 | 对应原 POC | 出口 |
|---|---|---|
| S01 原生 Linux 双架构 smoke | P01/P12/P13/P25 | 镜像 digest 与协议兼容；ARM64/AMD64 分别记录 |
| S02 HTTP 单机/横向扩展 | P01/P07/P14 | 1k/5k/10k RPS 作为阶梯目标，实际稳态偏差≤5%，扩展效率≥80% |
| S03 WS 单机密度 | P08/P10 | 1k/5k/10k，FD/端口/TLS/RSS，20s 心跳及独立控制 |
| S04 WS 集群 | P09/P10/P14 | 25k/50k/75k/100k，10万有效连接，60min ≥99.5% 目标；业务负载另行确认 |
| S05 长稳 | P11 | 10万连接、约定业务流量，24h 必验；72h 可按正式计划扩展 |
| S06 故障及数据面 | P15–19/P26–28 | 混合调度、停流、分区、重传、资源保护、备份、报告可信度 |
| S07 发布门禁 | 全部 | P01–29 原始证据及 Local/Scale 结果分离；基础版和 Scale 认证分别对照第 15 章的两级硬门槛，未达到则 No-Go 或重新评审 |

所有结果记录 profile、OS/arch、物理宿主、容器配额、引擎版本、计划/脚本/数据 hash、实际负载、延迟分布、错误、采样完整性、资源与停止时间。Local 与 Scale 报告使用独立标签、基线和存储 namespace；不把 Mock 容量当业务服务容量。所有测试结果初始为 NOT_RUN。

### 20.3 工程新增验收与实施顺序

| ID | 验收项 | 条件 |
|---|---|---|
| MAC01 | ARM64 混合开发 | bootstrap/dev 可重现；原生调试和容器健康 |
| MAC02 | 16GB 资源保护 | Profile 按需、宿主预算、压力降级、磁盘限制 |
| MAC03 | Runner 执行模式 | Native/Container 统一状态/租约/停止（P0）；Native 仅可信，容器隔离；K8s 模式随 FR29 的 P1 验收 |
| MAC04 | 四协议 Mock | HTTP、WS Mock 可配置故障和独立 ground truth（P0）；gRPC、Kafka Mock 随 F01 |
| MAC05 | AI 按需 | 云端默认，runtime 回收，模型不可用非 AI 功能正常 |
| MAC06 | PG/CH 轻量 | 配额/批写/TTL/备份，原始数据过期不影响报告 |
| MAC07 | 统一工程操作 | Makefile/Compose profiles、健康检查、无破坏性默认清理 |
| MAC08 | 双架构 | 原生构建、Linux ARM64/AMD64 各 smoke、镜像锁及 SBOM |
| MAC09 | 基线隔离 | Local 与正式环境不误比较；CI 门禁正确 |
| MAC10 | 两阶段 POC | Local 与 Scale 分别出具验收报告，硬门槛不缩水 |

实施建议：先 Mac 环境、HTTP 引擎和统一数据契约，再调度及 WS 控制原型，同时安排 Linux Scale 资源；在完整 UI/AI 产品定型前解决容量硬风险。沿用第16章18周参考计划，W1–2 Local 核心、W3–4 首轮 Scale（若资源未就绪则里程碑顺延，不能宣称通过），基础版/完整版持续补齐 Local 验收和 Linux 回归。实际工期取决于人力、环境和 POC 结果。

## 21. V1.2 参考与修订说明

### V1.2 修订变更清单（相对原基线 `a55fee5`）

来源：[V1.2 方案合理性评审](docs/reviews/V1.2-solution-review_2026-12-15.md)。以下变更已于 2026-12-15 确认；`docs/plans/V1.2-implementation.md`、`docs/plans/V1.2-traceability.md`，以及 005b 指标契约、005l 引擎指标、005p ClickHouse 验证三个切片规格的验收口径已同步。指标 schema v2 的实现（S005-B M07–M10）和对应精度验证（S005-P P05）已于 2026-12-15 完成。同日补充确认：对数桶的边界向上取整到微秒，P18 的区间相对宽度按「不超过 5%，加至多 1 微秒」执行。

| 评审条目 | 变更 | 章节 |
|---|---|---|
| C1 | 基础版 P0 收缩：AI 调试闭环、K8s 执行、gRPC/Kafka Mock、Helm/离线包、Locust DSL 编译移入 P1 | ADR 20；2.1；16 |
| C1 | 10 万 WS 连接改为 Scale 认证门槛，硬门槛分两级 | ADR 21；2.1 FR14；15；20.2；20.3 |
| C2 | 延迟直方图改为 schema v2 对数桶并增加 SLO 阈值精确计数，门禁跨限判 INCONCLUSIVE，P18 改写 | ADR 24；8.2；8.3；10；15；20.1 |
| C3、W5 | W1–2 出口增加本机负载实测和指标精度证据，明确顺序约束和代码位置 | 16；17 |
| W1 | 在线控制分级，RPS/TPS 在线调压降为 P1 并须经 POC | ADR 23；2.1 FR11；4.3；6.1；16；17 |
| W2 | K8s 执行只允许 Runner Pod 形态并定义停流约束 | ADR 25；6.2；19.8；17 |
| W3 | 第三方 Runtime 最多 1 个进入 P1 POC；P21 先冻结评估集，采纳率不作硬门槛 | ADR 26；9.1；15；16 |
| W6 | 报告提供现有监控系统的只读外链，不代理、不采集、不存储 | ADR 27；8.1；11.2 |
| S1 | 租约 TTL 按部署 Profile 配置 | 13；14 |

### 第二轮修订变更清单（竞品对比与独立部署确认，2026-12-15）

来源：[竞品调研与差距对比](docs/reviews/competitor-benchmark_2026-12-15.md) 第 5 节的 6 项决策，已逐项确认。文件名保持 V1.2；FR01–FR32、P01–P28 编号不变，新增项顺延编号。

| 决策 | 变更 | 章节 |
|---|---|---|
| D1 被测端主机指标 | 新增 ADR 28、FR33、P29；ADR 07、27 的范围收窄为不采集应用内部指标；probe 经 mTLS 遥测通道写 perf_gauge | 1；2.1；3.1；5；6；8.1；8.3；9.2；11.2；12；13；15；17 |
| D2 运行期规则与通知 | 新增 ADR 29、FR34、P29；规则只用窗口精确聚合值，停止复用手动停流路径 | 1；2.1；3.1；5；6.2；11.2；12；15；17 |
| D3 基础版引擎 | 新增 ADR 30；FR09 改为 k6 P0、Locust 原生脚本 P1；Locust 移入 W13–16 | 1；2.1；6；6.1；16；17 |
| D4 Lite 部署形态 | 新增 ADR 31；FR24、P25 改写为 3 个容器和全新机器安装验收；运行时依赖为封闭集合 | 1；2.1；6；14；15；16；17；19.5 |
| D5 前端交互采纳 | 新增 ADR 32；FR07、FR10、FR12、FR25 的验收条件补充；基础版导航和报告页签调整 | 1；2.1；3；3.1 |
| D6 落地方式 | 本清单；实施计划和追踪矩阵同步 | docs/plans |

新增工程参考（官方文档入口，具体版本需锁定并实测）：https://docs.docker.com/compose/how-tos/profiles/ ；https://docs.docker.com/build/building/multi-platform/ ；https://docs.docker.com/desktop/features/networking/ ；https://docs.orbstack.dev/ ；https://github.com/shirou/gopsutil ；https://grafana.com/docs/k6/latest/extensions/run/build-k6-binary-using-go/ ；https://clickhouse.com/docs/operations/settings/settings ；https://www.postgresql.org/docs/current/runtime-config-resource.html 。

V1.2 保留 V1.1 产品范围、四协议、k6/Locust、PTS 交互、ClickHouse、AI 生态、CI/CD、可选 MCP Server 默认关闭、Hybrid 和 10 万有效 WS；仍然不建设 SUT 应用内部 Monitor/Trace，主机级指标由 ADR 28 的 probe 采集。新增内容只改变研发方式、执行层兼容性、开发数据策略和验收阶段。未访问用户真实 Mac、未安装组件、未运行 Docker/SQL/Proto 或压测；示例配置及阈值必须在实际工程实现后验证，尤其 Kafka ARM64、ClickHouse 小内存运行、第三方 Agent、动态 k6 速率和 Linux 规模。原 V1.1 文件保留不覆盖。
