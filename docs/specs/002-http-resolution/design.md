# S002 设计

不可变 Pydantic 数据结构与纯解析器位于 http_spec。重复字段、未知字段、错误类型或不支持模式 fail closed。请求 JSON 使用规范化字符串承载，避免 frozen 模型内嵌可变 dict；严格 JSON 禁止重复键与非有限值。Header 输出小写、稳定排序，来源包含层级及版本引用，tombstone 也保留来源。

ProfileRef 使用 asset_id/version/content_sha256；registry 由服务端读取，内容 hash 必须与指定引用一致。相同 key 的重复注册拒绝，不依赖任意“最新版本”。执行覆盖 digest 绑定 layer 内容，批准对象还须匹配 project_id。安全策略不接受为 HttpConfig 字段，实际执行前仍需独立完整验证。

Snapshot 包含 resolved request、实际使用的不可变引用与来源、批准 ID，canonical JSON SHA256 校验并可序列化恢复。运行时使用新创建的上下文数据，绝不修改快照；SecretRef 由授权 resolver 注入；RuntimeRequest 不提供持久化接口，repr 隐藏 URL/headers/body。

变量仅支持 env/data/session/txn 的点路径；未定义报固定错误码，不返回上下文或密钥。整值 JSON 占位保持 bool/int/null/list/object；混合文本只允许 string/number/bool；动态 fn 和并行变量合并属于 S003，当前拒绝。base URL 为固定已校验 origin/path，不在运行期由变量改写；URL path 占位按一个路径段编码，query 使用 urlencode（支持重复 key）。这不等于已实现 SSRF 防护，发流仍需 B01 对最终 URL/DNS/redirect 验证。

Signer 是匹配版本引用的可信函数，收到最终 method/URL/body/headers；返回额外 Header，拒绝覆盖既有 Header 或非法值。具体 HMAC canonicalization 由每个签名器规定并单测，不能把一种自定义规范当作通用服务端协议。签名完成后 Header 再验证，防止签名适配器绕过注入检查。
