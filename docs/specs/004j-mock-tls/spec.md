# S004-J：Mock 的 TLS 与 https/wss 负载

依据 V1.2 第 20.1 节的 P08（WS 单机：1k/5k/10k，FD、RSS、TLS、心跳、重连）中的 TLS 一项，以及第 19.9 节对 HTTP 负载的要求。此前的本机证据都走明文回环；本切片给 HTTP Mock 和 WS Mock 加上 TLS：Mock 启动时生成一次性证书，平台用 https 和 wss 运行负载，并以 Mock 自己的握手与协商版本计数作为独立依据。证书校验始终保持开启，没有任何跳过校验的开关。FD、RSS、Linux 密度和每秒 500–2000 个连接的建连速率仍需一台 Linux 主机，不在范围内；本机数字不是容量承诺。

## 验收契约

| ID | 条件 |
|---|---|
| F01 | 两种 Mock 以 `-tls` 启动时各生成一个一次性证书链：P-256 的根证书和为 127.0.0.1 签发的服务证书，每次启动重新生成，有效期 24 小时。监听端口只接受 TLS 1.2 及以上的连接。启动时在标准输出宣布 `address`（`https://`）和 `ca`（根证书的 PEM）。不带 `-tls` 时行为与此前相同：明文，`address` 为 `http://`，没有 `ca` |
| F02 | 统计接口新增 `tls`：`handshakes` 是完成握手的 TLS 连接数，在握手被拒绝或以明文接入的连接不计入；`requests` 按协商出的协议版本统计经 TLS 送达的请求数。`business_requests` 只统计业务请求和成功的 WebSocket 升级，排除管理流量。明文 Mock 的 TLS 计数为零或为空 |
| F03 | `LoadSpec` 和 `ChainSpec` 的 URL 可以是 `https://`，`WsSpec` 的 URL 可以是 `wss://`，其余的目标限制与明文相同：只有回环的 Mock 夹具。是否走 TLS 只由 URL 的协议决定。走 TLS 的运行必须带上 Mock 宣布的根证书，缺少时在启动引擎前拒绝（`TLS_AUTHORITY_REQUIRED`）；明文运行不得携带根证书（`TLS_AUTHORITY_UNEXPECTED`）。运行器把根证书以 0600 写入运行目录，只通过环境变量 `SSL_CERT_FILE` 交给引擎，并设置 `GODEBUG=x509sslcertoverrideplatform=1`，让 macOS 上的 Go 读取这个文件而不是只查系统钥匙串 |
| F04 | 判定核对 Mock 的 TLS 计数。走 TLS 的运行要求 Mock 至少完成一次握手，并且每个请求都经 TLS 1.2 或 1.3 送达，否则为 INCONCLUSIVE `TLS_TRUTH_MISMATCH`；明文运行中 Mock 只要记录到任何 TLS 握手或请求，同样为 INCONCLUSIVE。其余的计数、故障和速率核对与明文运行相同 |
| F05 | 真实 k6 在本机执行三次运行并各重复 3 次，判定均为 PASS：https 的 echo 负载（100 RPS，20 秒）、https 的订单链路（每秒 50 条，20 秒）和 wss 的连接与消息（100 个连接，100 msg/s，20 秒）。每次运行的 Mock 计数里握手数不少于 1，所有请求的协商版本都是 1.2 或 1.3。引擎没有拿到根证书时，Mock 的证书被拒绝，没有一个请求成功。改动后完整的 P07 和 P10 门槛通过 |
