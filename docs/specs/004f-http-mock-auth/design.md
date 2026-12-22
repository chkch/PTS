# S004-F 设计

Go HTTP Mock 的 `Faults` 新增 `AuthMode` 和 `AuthFaultEvery`。登录成功后由 `credential` 按方式签发凭证并累计登录次数，鉴权故障按这个次数判定；之后三步由 `authorized` 按方式校验凭证。凭证的签发和校验都在 `decide` 的锁内完成。

JWT 用标准库实现：头部和载荷以 base64url 编码，签名是 HMAC-SHA256，密钥是常量 `fixture-jwt-secret`。Mock 是唯一的签发者和校验者，所以密钥公开且固定。`validJWT` 重新计算签名并用常量时间比较，再检查 `exp` 晚于当前时间。鉴权故障签发 `exp` 在 60 秒前的令牌。

API Key 与原有的 Bearer 令牌一样是 16 字节随机数的十六进制表示，区别只在请求头：`apikey` 方式读取 `X-API-Key`，另外两种方式读取 `Authorization: Bearer`。鉴权故障签发的 API Key 不登记，因此校验失败。

`ChainCounts` 新增 `AuthFault`，在签发会被拒绝的凭证时递增；被拒绝的请求照旧计入 `Unauthorized`。

平台的 `HttpFaults` 新增同名字段，`auth_mode` 是三个取值的字面量类型。链路脚本从配置得到方式：`apikey` 时把登录返回的凭证放进 `X-API-Key`，否则放进 `Authorization: Bearer`。`judge_chain` 在故障核对里加上「Mock 的 `unauthorized` 等于 `auth_fault`」。

`scripts/engine-load-p07.py` 的链路一组增加两个配置：`order-chain-jwt` 和 `order-chain-apikey`，各以每秒 50 条链路运行 20 秒，每第 4 次登录得到被拒绝的凭证。
