# S004-F：HTTP Mock 的 JWT 与 API Key 鉴权

依据 V1.2 第 19.9 节 HTTP 一行的「JWT/HMAC/API Key」。范围是给回环 Go HTTP Mock 的订单链路增加两种鉴权方式：Mock 自己签发并校验的 HS256 JWT，以及放在 `X-API-Key` 请求头里的 API Key；原有的不透明 Bearer 令牌保留为默认方式。两种新方式都可以按登录序号注入鉴权故障，分别签发已过期的 JWT 和已撤销的 API Key，让链路在登录之后的第一步被拒绝。HMAC 请求签名已由 `/v1/verify` 夹具覆盖；RS256 等非对称算法、令牌刷新和其他鉴权场景不在范围内。本机数字不是容量承诺。

## 验收契约

| ID | 条件 |
|---|---|
| F01 | `HttpFaults` 新增 `auth_mode`（`bearer`、`jwt` 或 `apikey`，默认 `bearer`）和 `auth_fault_every`（0–1000000，默认 0）。未知的鉴权方式或负数的故障间隔在 Mock 和平台两侧都被拒绝 |
| F02 | `jwt` 方式下，登录返回 HS256 签名的 JWT，含 `sub`、`iat` 和 `exp`，10 分钟后过期；签名密钥是公开的固定夹具密钥。之后三步接受 `Authorization: Bearer <JWT>`，Mock 校验签名和过期时间。签名不符、被篡改或已过期的 JWT 得到 401 |
| F03 | `apikey` 方式下，登录返回随机 API Key，之后三步接受 `X-API-Key: <key>`。一种方式的凭证不能用于另一种方式：`apikey` 下 Bearer 头得到 401，`jwt` 和 `bearer` 下 `X-API-Key` 得到 401 |
| F04 | `auth_fault_every` 为 n 时，每第 n 次登录得到的凭证会被 Mock 拒绝：`jwt` 方式下是 60 秒前就过期的 JWT，`apikey` 方式下是没有登记的 API Key。统计接口的 `chain` 新增 `auth_fault`，记录这样的登录次数；被拒绝的请求计入 `unauthorized` |
| F05 | 链路脚本按 `auth_mode` 携带登录得到的凭证。判定在 S004-E 的核对之外要求 Mock 的 `unauthorized` 等于 `auth_fault`：客户端总是原样发送得到的凭证，没有被注入却出现的拒绝说明客户端用错了凭证，判为 FAIL |
| F06 | 真实 k6 在本机以每秒 50 条链路运行两种新方式各 20 秒，各重复 3 次，`auth_fault_every` 为 4，判定均为 PASS。约 1000 次登录中约 250 次得到被拒绝的凭证，约 1000 次下单中约 250 次得到 401 并使链路停止，查询和撤销各约 750 次；Mock 的 `unauthorized` 和 `auth_fault` 都等于被拒绝的下单数 |
