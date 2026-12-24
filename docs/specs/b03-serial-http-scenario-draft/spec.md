# B03 串行 HTTP 场景草稿校验

`POST /api/v1/projects/{project_id}/http-scenario-drafts/validate` 接收 `mode: serial` 与 `steps` 数组。数组须含 1–100 步，JSON 正文上限 64 KiB。每步使用现有 HTTP 发布引用结构，带项目、请求标识、最多 128 位的正整数固定版本和 SHA-256 内容摘要。可以重复引用同一固定版本。数组顺序即串行顺序。

沿用项目编辑授权，先于读取正文和查询发布记录。正文结构非法或任一步跨项目返回 422，错误码 `HTTP_SCENARIO_DRAFT_INVALID`，仅含固定错误码。所有步骤通过结构和项目检查后，按原顺序用现有只读发布解析器核验。未发布返回 404，摘要不符返回 409，损坏或存储不可用沿用解析器的 500 或 503。只返回完整成功结果或首个失败。

返回 200 和 `Cache-Control: no-store`。结果包含 `mode` 与按原顺序核验的步骤；发布更新版本后，旧引用仍解析到旧版本。校验只读取固定版本和发布记录。

## 验收

在 SQLite 临时文件及隔离 PostgreSQL schema 中，通过实际控制面 ASGI 路由验证，并使用控制面 API 创建合成发布记录。校验不同请求、更新版本、重复引用及提交顺序，检查认证、编辑权限、跨项目、未发布、摘要冲突及非法草稿。测试拦截目标 DNS 和连接，检查发布记录数量与提交前一致。

## 保存与固定版本读取

`PUT /api/v1/projects/{project_id}/http-scenario-drafts/{scenario_id}/versions/{version}` 接收与校验入口相同的正文。项目编辑授权先于正文读取。场景标识沿用资产标识约束，版本使用 1–128 位十进制正整数，不允许前导零。保存先复用串行步骤校验，全部通过才按项目、场景标识与版本原子写入。保存正文包含有序的完整发布引用，同一引用可重复出现。内容摘要为规范化 JSON 的 SHA-256，数组顺序参与摘要计算。

`GET` 在同一路径读取该项目和场景的指定版本，校验存储摘要及草稿结构。读取使用保存的引用，无需查询最新 API 或重新解析发布记录。保存和读取成功均返回 200、`Cache-Control: no-store` 及 `project_id`、`scenario_id`、`version`、`status: draft`、`content_sha256` 和 `draft`。完全相同的内容重试返回原结果。相同键提交另一份有效草稿（包括改变步骤顺序）返回 409 和 `HTTP_SCENARIO_DRAFT_VERSION_CONFLICT`，保留首个提交。缺失、损坏或场景存储不可用分别返回 404 / `HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND`、500 / `HTTP_SCENARIO_DRAFT_VERSION_CORRUPT` 或 503 / `HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE`。发布校验失败沿用校验入口状态和固定错误码。

SQLite 与 PostgreSQL 沿用已存在的不可变版本行模型。PostgreSQL 部署先应用 `0015_http_scenario_drafts`。在隔离的两种存储上通过控制面入口验证精确重试、并发冲突、跨项目引用及访问拒绝、错误提交留空、目标 API 更新后原引用与顺序不变，以及控制面重启后固定版本读回。

## 串行步骤失败策略

每个步骤在原发布引用字段旁接受 `on_failure`，对应 [V1.2 第 5 节](../../../AI-Performance-Platform-V1.2.md#5-统一-test-spec-与执行语义) 步骤的 `onFailure`。当前唯一值及缺省值均为 `stop_transaction`，表示失败时终止当前事务，后续串行步骤不再执行。显式 `null`、其他值和场景级字段均返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。失败策略在解析发布引用前校验。

校验和读写响应逐步返回显式策略。新版本的规范化正文和摘要包含每一步的策略，省略和显式提交默认值等价。历史版本读回时补齐默认策略，并保留原存储正文及其摘要。以同键重新提交等价历史草稿时返回原版本和摘要；更改步骤仍返回 409。此契约只进行离线校验与版本保存。

验收复用 SQLite 和隔离 PostgreSQL 的实际控制面入口。覆盖缺省与显式提交、非法策略立即拒绝且无写入、新版本摘要及重启后读取，以及历史正文读回、等价重试与冲突。合成夹具拦截目标 DNS 查询和连接。

## 项目内浏览器编辑

在已配置固定版本存储的控制面打开 `/projects/{project_id}/http-scenario-drafts`。项目由路径确定。为每一步输入已发布请求 ID、固定版本和 64 位小写十六进制摘要。页面先用同项目发布查询核验完整引用，成功后才追加。列表按提交顺序显示项目、请求、版本和摘要。允许相同引用重复出现，可逐步上移、下移或移除，保存时要求 1–100 步。

保存调用同项目场景版本 PUT，成功后以响应的实际顺序、固定引用和场景摘要更新显示。修改步骤会清除已保存提示。已占用的版本仍遵守不可变版本规则。保存或读取成功后将场景 ID 和版本留在页面查询参数。刷新后重新输入项目访问令牌，点击「读取固定版本」以 GET 恢复同一草稿。请求和读回均须保留最多 128 位的整数版本。

所有 API 调用同源，沿用项目编辑权限。访问令牌只在当前页面使用和发送于授权头。错误只显示固定提示，页面仅展示引用数据，不解析或展示请求配置和秘密。流程范围限于草稿编辑，全程零目标请求。

### 浏览器验收

使用实际控制面、临时 SQLite、合成项目和真实 Chromium。先验证页面在基线缺失。覆盖已发布引用的精确核验、重复加入、调序、版本保存、版本冲突、刷新后按同一版本读回，并核验整数精度及响应顺序。匿名、只读与跨项目请求须拒绝，失败响应不得展示后端详细内容。浏览器连接限制到本地控制面，合成目标 DNS 与连接须为零。

本轮在 Chromium 156、Playwright 1.66.0 和 Uvicorn 0.56.0 上验证。基线 `d12757e` 的两项用例因页面返回 404 失败，接入后两项通过。

```sh
PTS_TEST_CHROMIUM=/absolute/path/to/chromium \
  uv run --locked --with playwright==1.66.0 --with uvicorn==0.56.0 \
  pytest -q tests/browser/test_b03_scenario_draft.py
```

## 固定草稿离线快照

`GET /api/v1/projects/{project_id}/http-scenario-drafts/{scenario_id}/versions/{version}/snapshot?content_sha256=<摘要>` 沿用草稿固定版本读取的项目编辑权限、场景标识和版本约束。认证及授权先于路径、摘要校验和资产查询。必须提供一个小写十六进制 SHA-256 草稿摘要。摘要缺失、重复或格式非法返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`，与固定草稿记录不符返回 409 / `HTTP_SCENARIO_DRAFT_REF_MISMATCH`。缺失、损坏或不可用的草稿沿用固定版本读取错误。

服务端读取并核验该草稿版本，通过 B02 已发布 HTTP API 快照入口所用的存储方法，按原顺序逐步核验项目、请求、固定版本和发布摘要。重复步骤逐项保留。任一步失败时返回首个错误，沿用 B02 的固定错误码，不返回部分结果。

成功返回 200、`Cache-Control: no-store` 及 `schema_version: 1`、`payload`、`digest`。`payload` 包含 `project_id`、`scenario_id`、`version`、草稿 `content_sha256`、`mode: serial` 和有序 `steps`。每一步包含 `on_failure` 和完整的 B02 `snapshot`，其 `payload.publication` 记录固定 API 引用。外层 `digest` 为规范化 `payload` JSON 的 SHA-256，覆盖草稿身份、原摘要、步骤顺序、重复项、逐步发布快照和失败策略。历史草稿补齐默认失败策略后生成快照，并保留历史正文的摘要。新版草稿或 API 发布不改变旧快照。

快照按需生成，存储只读。逐步快照保留固定密钥引用，生成过程不查找密钥、不准备运行时请求、不解析目标或建连。整链执行、调度和发布场景留待后续切片。

### 快照验收

通过实际控制面工厂、临时 SQLite 和隔离 PostgreSQL schema 验证。使用合成草稿和发布资产，覆盖重复步骤、原顺序、固定 API 版本及摘要、失败策略、历史草稿摘要、场景身份与快照摘要绑定。发布新版 API、保存新版草稿并重建控制面后，旧快照逐字节相同。验证匿名、只读、跨项目、无效或不符摘要、损坏草稿、跨项目步骤、未发布版本、发布摘要冲突和发布记录损坏。探针拦截目标 DNS 与连接，并复查离线读取未改动版本记录。

## 串行步骤变量声明与引用

每一步可选填 `extract` 和 `variables` 两个映射，沿用 [V1.2 第 5 节](../../../AI-Performance-Platform-V1.2.md#5-统一-test-spec-与执行语义) 的事务变量写法。`extract` 将变量名映射到非空的选择器文本（例如 `{"sample_id":"$.data.id"}`）。`variables` 将参数名映射到一个完整的 `${txn.<变量名>}` 引用。参数名和变量名由 ASCII 字母或下划线开头，后接 ASCII 字母、数字或下划线。引用区分大小写。

按步骤顺序先检查当前步骤的引用，再登记该步的声明。引用只能指向已在前序步骤声明的变量。同一步首次声明、后续声明、缺少声明或非完整事务引用均在草稿校验和保存入口返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。选择器只保存文本，两种入口只做静态检查。

校验、保存、读回及固定草稿快照逐步保留非空映射。映射参与各自的规范 JSON 摘要。空映射与省略等价，历史无变量草稿、快照及精确重试保留原摘要。快照模型独立验证同一顺序约束。

## 离线准备下一串行步骤

内部入口 `prepare_next_serial_step` 接收已校验的 `SerialHttpScenarioSnapshot`，以及从第一步起按快照顺序排列的连续合成响应。每个 `SerialHttpStepResponse` 由调用方提供 `succeeded`（该步是否成功）和可选 UTF-8 JSON 正文 `body`。空前缀准备第一步，全部步骤成功完成后返回 `None`。响应超过快照步数时拒绝该前缀。

成功响应只在该步骤声明了 `extract` 时解析正文。选择器沿用 `$.data.id` 形式，从 JSON 根对象逐层取字段，每段采用前述 ASCII 名称语法，区分大小写。选中的 JSON 值保留原类型。缺失字段、非对象中间节点或 `null` 均视为缺值，空字符串、`false` 和 `0` 保留原值。同名变量取最近一次成功提取。仅按下一步的 `variables` 映射，把值绑定至该步的参数名。准备结果包含固定发布快照和本次调用的临时参数。发布草稿当前只接受字面量请求，参数在此阶段保留于独立映射中。

`stop_transaction` 遇到前序失败立即返回 `SERIAL_STEP_FAILED`。选择器不受支持、提取所需正文缺失或非法、字段缺值分别返回 `SERIAL_EXTRACT_SELECTOR_UNSUPPORTED`、`SERIAL_EXTRACT_BODY_INVALID`、`SERIAL_VARIABLE_MISSING`。错误均阻止本次前缀准备任何后续步骤，返回固定错误码。响应正文和准备参数不出现在对象 `repr` 中，也不写日志或持久化。入口仅做内存准备，供合成响应回归使用。FR05 保留 `IN_PROGRESS`，P05 实际串行业务及指定环境验收保留 `NOT_RUN`。

## 离线请求查询参数绑定

离线调用方通过 `prepare_serial_http_request(prepared, query_bindings=...)` 显式声明「步骤参数名 → 已发布 query 键名」。映射须覆盖本步全部参数，且每个目标须是固定请求中恰好出现一次的 query 键。键名区分大小写。拒绝未知或未映射的参数、重复目标、未发布的目标及有歧义的重复 query 键。映射仅能替换指定 query 的值。方法、路径、origin、Header、凭据、正文和运行配置均来自原快照。

值沿用 S002 的标量转换与 query 编码。值中的模板样式文本按字面编码，对象、数组和 null 返回 `VARIABLE_TYPE`。无参数且省略或传入空映射时沿用原请求准备逻辑，固定快照字节与摘要保持原样。入口在内存中生成 `RuntimeRequest`，无签名回调、SecretRef 解析器或网络调用。错误只暴露固定码。

### 固定步骤绑定声明

串行步骤可保存 `query_bindings`，格式沿用离线入口的「步骤参数名 → 已发布 query 键名」。仅绑定 query 时，非空声明必须覆盖该步全部 `variables` 参数，引用仍须通过前序声明校验。映射中的目标不能重复，并且每个目标须在该步固定发布版本的 query 中恰好出现一次。校验和保存入口拒绝非法声明，返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。

非空声明随步骤校验、保存、读回并进入固定快照，计入草稿及快照摘要。相同声明精确重试返回原版本，变更声明须保存到新版本。空映射与省略等价，历史草稿及快照沿用原摘要。离线准备默认使用固定声明，调用方仍可为无声明的历史步骤传入映射。固定步骤拒绝与声明不一致的调用方映射，返回 `SERIAL_QUERY_BINDINGS_INVALID`。

### 固定快照两步离线验收

保存并读回完整的两步固定场景快照后，调用 `prepare_next_serial_step` 选择步骤，再调用 `prepare_serial_http_request` 生成临时请求。空响应前缀准备首步。合成的成功响应按首步 `extract` 提取值，经次步 `variables` 和固定 `query_bindings` 交给 S002 编码。调用方只提供快照和响应前缀，绑定仅替换对应 query 值。绑定值只进入临时请求的目标 query，其他响应值不进入请求，响应、准备对象及请求的文本表示不暴露这些值。

首步失败、响应正文无效或提取值缺失时，只返回固定错误码，且不调用请求渲染。两步都完成时返回 `None`。验收在进程内使用合成数据，探针拦截 DNS 和目标连接，并核对场景快照字节及摘要。P05 整链验收保留 `NOT_RUN`。

## 固定步骤离线 JSON 请求正文绑定

串行步骤可声明 `body_bindings`，将一个步骤参数映射到该步发布请求 JSON 根对象中已有的单个标量字段。字段名区分大小写，采用 ASCII 标识符。声明与固定 `query_bindings` 合计须恰好覆盖本步参数，一个参数只允许一个目标。无正文、非对象、未知字段、非标量目标或歧义声明在草稿入口返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。

从前序合成响应提取的字符串、布尔值和有限数字以原 JSON 类型进入该字段，模板样式文本按字面值序列化。非标量、非法字符串或非有限数字返回 `VARIABLE_TYPE`，缺值沿用 `SERIAL_VARIABLE_MISSING`。固定快照决定方法、目标、Header、凭据和运行配置。合成值只进入临时请求，不出现在响应、准备对象、请求的文本表示或错误中。

声明随固定版本保存并计入草稿和快照摘要，空映射与省略等价。已保存的历史版本及字节沿用原样。通过离线准备入口验证，P05 正式运行和指定环境验收保留 `NOT_RUN`。

## 固定步骤离线合成 Bearer 绑定

步骤可通过 `synthetic_bearer_parameter` 将本步唯一的变量参数绑定到固定的 `Authorization: Bearer` 头。声明必须引用前序步骤，且与 query、JSON 正文绑定互斥。仅允许固定发布 origin `https://example.invalid`。存在显式鉴权、Authorization 头、任意 SecretRef、签名引用或执行覆盖审批时拒绝绑定。校验和保存入口返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。

只有当前响应前缀中通过失败策略和断言检查的前序步骤才能提供值。缺值沿用 `SERIAL_VARIABLE_MISSING`。严格匹配唯一的公开合成值 `p05-offline-fixture-only`，其他值或类型均返回固定码 `SERIAL_SYNTHETIC_BEARER_INVALID`。提取后只保留匹配结果，合成值仅出现在临时请求的固定授权头中。调用方不能覆盖固定绑定。声明参与草稿及快照摘要，省略时沿用原字节和精确重试。通过 ASGI 保存及读回固定版本，再调用原进程内准备入口验收，探针拦截 DNS 与目标连接。P05 正式运行和指定环境验收保留 `NOT_RUN`。

## 固定步骤离线状态码断言

串行草稿的每一步可选填 `expected_status`，沿用 [B02 状态码断言](../b02-controlled-http-debug/spec.md#响应断言) 的严格整数 100–599 和等值比较。显式 null 及其他非法值在校验和保存入口返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。已声明的值随草稿版本固定并进入快照，参与两处摘要。省略字段时沿用原序列化、摘要和精确重试行为。

调用方通过合成响应 `SerialHttpStepResponse.status_code` 提供实际状态。对于声明断言的已完成步骤，缺少状态、非整数或不等于预期值均按 `stop_transaction` 返回 `SERIAL_STEP_FAILED`，先于该步正文解析、变量提取和次步准备。匹配状态仍要求该步的 `succeeded` 为真。未声明断言的固定步骤继续只用 `succeeded` 判定。最后一步同样检查断言后才报告完成。验收使用合成响应和离线请求准备。

## 固定步骤离线 JSON 正文断言

串行草稿的每一步可省略 `body_assertion`，或声明单条 `{"path":"$.data.code","equals":0}`，对应 V1.2 §5 的路径等值示例。路径沿用变量提取支持的固定对象字段路径，每段匹配 `[A-Za-z_][A-Za-z_0-9]*`。预期值限 JSON 字符串、布尔、整数和有限浮点数。校验和保存拒绝 null、容器、额外字段、数组下标、通配符和其他表达式，返回 422 / `HTTP_SCENARIO_DRAFT_INVALID`。

声明随固定草稿版本保存、读回及进入离线快照，并参与两处摘要。精确重试保留原版本，变更断言须使用新版本。省略声明时保留历史草稿和快照的原字节及摘要。

离线准备先检查步骤成功状态及已声明的状态码，再按现有严格 UTF-8 JSON 规则解析合成正文。正文断言与变量提取共用一次解析。断言须在变量提取前通过，值的类型和值均须相同。例如整数 `1` 与 `true`、`1.0` 或 `"1"` 不等。正文缺失或无效、路径缺值、遇到非对象、值为 null 或不匹配时，按 `stop_transaction` 返回固定码 `SERIAL_STEP_FAILED`，阻止该步变量提取及后续准备。最后一步也须通过断言才报告完成。错误和对象文本表示不回显合成正文、实际值或预期值。验收通过 SQLite 与 PostgreSQL 的现有离线 HTTP 资产用例执行，拦截目标 DNS 和连接。P05 整链和指定真实环境验收保留 `NOT_RUN`。

## 固定串行快照执行准入

`POST /api/v1/projects/{project_id}/http-scenario-drafts/{scenario_id}/versions/{version}/execution-admission` 检查当前操作者、固定快照和当前审批。正文只接收 `environment`、固定草稿的 `content_sha256` 和离线快照响应的 `snapshot_digest`。请求须为未压缩的 JSON，限 1 KiB，禁止重复键和额外字段。仅项目 operator 或 admin 可提交，角色初检先于正文读取。服务器按路径和草稿摘要重建固定快照，校验其中每步的固定发布引用和摘要，并比对调用方固定的快照摘要。未知版本或引用、摘要不匹配、损坏记录与不支持的环境均拒绝。

使用现有 PostgreSQL 执行审批库存。运维用固定快照完整响应的规范 JSON SHA-256 作为审批的 `plan_sha256`，其中包括快照模式版本、项目、场景版本和有序步骤。目标是从所有步骤的固定 HTTP base URL 推导的去重 origin 集合，按 B01 规范化并与审批完整集合精确匹配。项目成员与现行审批在项目事务锁下重检，沿用 B01 准入审计。运维撤销审批后，同一副本上的下一次检查即拒绝。包含离线合成 Bearer 绑定的快照即使有匹配审批也直接拒绝。

成功为空 204，表示一次准入检查通过。响应无凭证或执行输入，唯一写入为现有决策审计。此入口不解析目标 DNS、不连接目标、不预留租约、不写 Outbox 或 Runner 命令。APP/Runner 正式串行执行与指定环境验证待单独授权，P05 两项保持 `NOT_RUN`。

### 串行步间重新准入

每步准备和调度前，按同一项目、环境、场景版本、草稿内容摘要及快照摘要重检当前成员与审批。审批继续匹配完整快照的计划摘要和全部 origin。任一步被拒绝时结束本次串行调度。历史版本的审批和前一次 204 均不能作为当前步骤的授权。含离线合成 Bearer 绑定的快照沿用整份快照拒绝规则。

隔离 PostgreSQL 回归经真实控制面保存、发布并读回两个合成固定场景版本。进程内传输收到首步一次并返回 200，随后从现有审批库存撤销当前版本，只保留同一 origin 集合的历史版本审批。次步以原摘要重新准入时返回 403，调度立即停止。回归核对固定快照读回、相同计划摘要的两条准入审计、零租约、零 Outbox 和零 Runner 命令。探针禁止目标 DNS 和连接。缓存首步准入的变体验证次步会触发意外调度断言。配套准入回归覆盖完整 origin 匹配和匹配审批下的离线合成 Bearer 拒绝。设置隔离测试库 `PTS_TEST_POSTGRES_DSN` 后，可运行 `uv run --locked pytest -q tests/integration/test_http_draft_assets.py -k 'p05 and (execution_admission or step_denial)'` 复跑。

受控回归的调度在测试进程内。现有 Runner `AuthorizeConnection` 通过证书节点、已暂存命令、fencing token 和计划摘要重检，`FormalPlan` 表达单个固定 HTTP 快照和一个 origin。串行准入的 204 没有可绑定到该协议的命令。后续受控 Runner 验收须先定义完整串行计划和固定步骤与可信命令的绑定，再验证同一串行审批、有效租约和 Runner 本地 origin/IP/端口白名单的逐连接重检。

### 串行命令绑定契约

暂存边界必须从服务端重建的固定快照计算 B03 准入使用的完整 `plan_sha256`。步骤身份由快照中的 **从 1 开始的序号**和该位置的完整步骤对象的规范 JSON SHA-256 组成。完整步骤对象包含发布快照及步级声明。即使两个位置引用同一发布快照，或者步骤字节完全相同，序号也可区分它们。命令必须在暂存时固定一个确切步骤，并持久绑定计划类型、完整摘要、步骤身份、项目、环境、证书映射的节点、命令 ID 和 fencing token。

逐连接重检以证书映射取得节点，在现有项目及租约锁内读取仍有效的已暂存命令，逐项比较绑定并重算完整摘要及该位置的步骤摘要。请求所指步骤必须等于暂存选定的步骤，单纯证明步骤属于计划不足以放行。缺少绑定、步骤不符、节点或命令不符、fencing token 不当前或过期、摘要不符均拒绝。复用 B03 完整目标 origin 集合的项目审批及 Runner 对该步 origin、解析 IP 和端口的精确白名单。含离线合成 Bearer 绑定的整份快照沿用 B03 拒绝规则。旧单快照授权只适用于原命令，不得用于串行步骤。

#### PostgreSQL 内部步骤身份

可信控制面以既有暂存命令 ID、节点、当前 fencing token、固定场景引用和步骤序号登记串行身份。服务端在项目和租约锁内从已有不可变版本库重建场景，校验场景内容摘要及快照摘要，并要求所选步骤的发布快照与原命令的发布快照一致。登记和读取均为原命令成员重检单快照审批及完整串行审批。记录固定项目、环境、原命令与发起成员、场景引用、完整计划摘要和该位置步骤摘要。精确重试复用记录，同一命令换绑失败。

独立记录只保存身份和摘要。内部读取重新校验当前命令、节点、租约与审批，并从固定版本重算身份。调用方提交的身份须逐项与持久记录和重算结果一致。既有单快照读取和授权继续使用其原有计划，投递查询不读取串行身份表。

隔离 PostgreSQL 验收覆盖新实例读回、步骤相同但序号不同、身份或存储摘要修改、错命令、错节点、旧 token、审批撤销、合成 Bearer 拒绝，以及原单快照正向对照。探针禁止目标 DNS 和连接。RPC 步骤身份传递待后续接入，精确端点白名单位于 [Runner 的目标客户端路径](../../../runner/plan.go)。P05 正式运行和指定环境验收保持 `NOT_RUN`。

### D09 S01 mTLS 步骤授权

`AuthorizeSerialConnection` 接收命令与 fencing token，以及 `SerialStepIdentity(plan_sha256, step_number, step_sha256)`。完整串行摘要和位置摘要均为小写 SHA-256，步骤序号为 1–100。节点仅从证书映射取得；Gateway 显式 `serial_step_nodes` 默认空，必须属于正式发布节点。CLI 对应 `--serial-step-nodes`，沿用有界、无重复节点清单读取。

RPC 复用同锁事务的 `recheck_staged_serial_step`；不存在、换位、同摘要不同位置、存储损坏、过期或当前授权撤销均拒绝。它不登记身份、不预留资源、不改完成状态。Go 提供有界 `AuthorizeSerialStep` 调用；真正运行时仍需逐连接调用并保留数字端点白名单。S01 只完成传输契约，完整串行调度和实际响应提取待 S02/S03，见[验证记录](../../poc/D09-serial-validation.md)。

### D09 完整串行参数计划与内部预留

`SerialDatasetExecutionSelection` 固定 `kind=serial`、参数版本/ref/策略及 `SerialScenarioVersion`（project/scenario/version/content/snapshot 摘要）。内部预留在 PG 项目锁内读取不可变版本库，构建 `SerialDatasetExecutionPlan`；审批摘要覆盖整个计划，不能用仅场景或单 API 的审批替代。预留复用原资源/唯一行段/计划/Outbox 原子事务及当前成员重检，暂存再次复核完整审批。

新增类型默认不进入旧投递与单快照授权。`list_staged_serial_commands` 是内部检查入口，不是运行权限。公开串行提交和完整事务 Worker 尚待后续接入；旧 `/runs` 单任务契约继续拒绝此选择器。完整进度需要固定行、确切步骤和 revision，原 `serial_step_identities` 记录继续不可换绑。

### S03c 内部事务进度

新完整串行命令使用独立 `serial_command_progress` 和 `serial_step_receipts`。事务位置从分配行段 start 开始，指行段内按读取策略运行的事务序号；不传参数值。当前完整计划摘要、事务位置、步骤号/摘要及 revision 必须全部匹配。一次只领取一个新连接许可，同步重复许可拒绝；未发出请求的失败可按 stop_transaction 结束该事务。

完成回执有幂等键，同身份同 outcome 重复返回原进度，不重复推进；不同 outcome、旧/未来 revision、越界、节点/fence/审批错误均拒绝。最后一步或失败进入下一个事务；全部行处理后 progress.complete 不替代停流证明或指标判定。每次从有界回执重建状态，损坏或丢失不自动修复成成功。最多20事务、100步骤、256KiB完整计划；SQL及锁局部3秒超时。

这些是内部 PG 契约，S01 的原 RPC 仍未开放完整命令。后续须加入明确字段/能力、正式 Worker、真实参数绑定、指标与独立进程整链，才能称为正式串行任务。

### S03d 完整执行位置的 RPC

原 `SerialStepIdentity` 追加 optional `row_index` / `revision`，必须成对存在且非负；完整计划使用这两个字段分派到 PG 单次许可。无此字段只能走旧 S01 元数据，旧命令和完整命令不互相降级。

`ConfirmSerialStep` 绑定 command/fence/完整step，并要求 optional succeeded 显式存在；false 也需同样的当前节点、启用清单和完整进度。精确重复 ACK 返回原进度；未经许可的成功、改 outcome、错位置、缺字段、过期/撤权均拒绝。Go客户端限5秒并检查回执推进形状，调用方还须以固定完整计划核对最终行段和步骤数。此RPC不会自动投递或执行串行任务。
