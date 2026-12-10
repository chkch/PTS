# S002：HTTP 配置解析与运行时准备

来源：V1.2 §4.1–4.2、§5、§12，FR02/FR03/FR08；覆盖 P03 的领域行为。状态：实施中。

## 范围与循环

1. 公共配置：平台 < 项目 < 环境 < 场景 < 链路 < API < 获批执行覆盖；Header 大小写不敏感、tombstone；超时/TLS/redirect/retry 默认；显式版本引用、项目隔离、发布状态和 digest；冻结快照。
2. 变量：显式 env/data/session/txn 命名空间，缺失时报错；JSON 全值占位保持类型、嵌入占位仅允许标量；路径段与 query 正确编码，拒绝请求头注入。
3. 运行时：只解析授权 SecretRef；密钥不进入快照；所有渲染和密钥注入完成后调用匹配版本的签名器，最终再验证请求头。运行时数据仅短暂驻内存，repr 不展示请求内容。

首期支持 HTTP 方法、重复 query、JSON body、Header、Bearer/无鉴权、超时/TLS/redirect/retry。Basic/API Key 可经 Header SecretRef 表达；OAuth 刷新、HMAC 具体业务规范、multipart/form/raw、hook、完整 DSL 和执行器后续实现，未知字段或不支持配置拒绝。签名由版本锁定回调执行，不伪造通用 HMAC 算法。当前不发流、不提供授权/白名单/API/数据库。

## 验收

| AC | 条件 | 用例前缀 |
|---|---|---|
| H01 | 乱序层按固定优先级应用；同层重复拒绝；显式执行覆盖必须匹配服务端批准的 project 和 override digest | test_precedence / test_override |
| H02 | Header 大小写归一，删除继承值、重新添加、同一配置内大小写重复拒绝 | test_header |
| H03 | 未给定时 TLS=true、redirect=false、重试=0；非幂等默认不重试；超时为正数；安全约束不进入可覆盖配置 | test_defaults / test_invalid |
| H04 | 引用必须为同项目、已发布、指定版本且内容 SHA256 正确；缺失/重复/不匹配拒绝 | test_profile |
| H05 | 快照不可变、JSON body 规范化、digest 可验证，草稿/注册表变化不影响已冻结结果 | test_snapshot |
| H06 | 缺变量/未知命名空间拒绝；JSON 类型保持；路径/query 编码；Header CRLF 拒绝 | test_render |
| H07 | SecretResolver 仅在运行时访问引用；失败不回显秘密；Bearer no-auth 显式覆盖；快照永不记录解析后的密钥 | test_secret / test_auth |
| H08 | Signer 在最终 URL/body/headers 完成后调用一次；必须匹配 signer_ref；签名返回值也做 Header 校验 | test_signer |

执行覆盖批准对象及 profile registry 来自可信服务端；这不是公共 API 接收的信任声明。预检/编译通过也不是目标执行许可。SecretResolver 必须完成项目/run 级授权；本切片只强制走该接口，不提供密钥管理或伪造审批。
