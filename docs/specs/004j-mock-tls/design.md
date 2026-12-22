# S004-J 设计

## Mock

每个 Mock 新增 `tls.go`。`EnableTLS` 在第一次调用时生成证书链：根证书自签，服务证书由根证书签发、公钥为 P-256、使用者可选名称只有 127.0.0.1；再次调用返回同一份。根证书的 PEM 由 `AuthorityPEM` 给出，启动时写在标准输出的 `ca` 里。

`TLSListener` 把监听器包成 TLS 监听器，返回的连接是 `countedConn`。它实现 `ConnectionState` 和 `HandshakeContext`，所以 Go 的 `http.Server` 像对待 `tls.Conn` 一样对待它：由服务器自己发起握手，请求的 `TLS` 字段照常填好，明文请求访问 TLS 端口时仍由服务器回 400。握手成功后计一次：服务器通过 `HandshakeContext` 发起握手时在返回后计数，没有发起时在第一次读取后计数，两条路径共用一个 `once`。握手被对方拒绝或以明文接入的连接，握手没有完成，不计。

`ServeHTTP` 在每个请求到达时按 `r.TLS.Version` 把请求计入该 namespace 的 `tls.requests`，版本的写法是 `1.2`、`1.3`。其中包括管理请求。`tls.business_requests` 单独统计经 TLS 收到的业务请求或成功升级的 WebSocket 连接。统计接口在返回前把 `handshakes` 写入副本。`-tls` 是 `cmd/mock-http` 和 `cmd/mock-ws` 的命令行开关。

没有采用 `http.Server` 的 `ConnState` 钩子计数：它只在连接的第一个请求到达时触发，握手完成后没有发请求就被放弃的连接永远不会被计入，而且这个时刻取决于客户端何时放弃。

## 平台

`engines/tls.py` 中的 `authority_pem` 在创建运行目录之前核对根证书：走 TLS 的运行必须带上它，明文运行不得带上，内容必须是单张可解析的 PEM 格式 CA 证书；`authority_env` 把根证书写入运行目录并给出引擎的环境变量。

`SSL_CERT_FILE` 在 macOS 上的行为随 Go 的版本变化。Go 1.26 及以前在 macOS 上完全忽略这个变量，所有证书都交给系统校验器，只认钥匙串里的根证书。Go 1.27 起设置了这个变量就改用 Go 自己的校验器并读取该文件，但只有主模块声明 `go 1.27` 或更高的程序才默认开启，旧模块需要 `GODEBUG=x509sslcertoverrideplatform=1`。k6 2.4.0 的主模块早于 1.27，所以运行器同时设置这两项。

`SmokeSpec` 仍然只接受明文 URL：冒烟和调试入口没有传递根证书的途径。`SmokeSpec.describes` 把 https 读作 http 后套用同一套夹具规则，供 `LoadSpec` 和 `ChainSpec` 的 URL 校验复用；`WsSpec` 的正则改为接受 `wss://`。三个规格各有一个只读的 `tls` 属性，由 URL 的协议决定。

`run_process` 新增 `extra_env`，只允许传入指定的证书环境变量。`SSL_CERT_DIR` 指向运行目录下的空目录，防止 Linux 同时从系统证书目录载入其他 CA。`run_load`、`run_chain` 和 `run_ws` 新增 `ca_pem` 参数。

三个判定通过 `tls_truth_reason` 核对 TLS。加密运行要求握手数不少于 1、`business_requests` 与业务请求或成功升级的连接总数一致、`requests` 各版本之和覆盖业务计数，且版本仅有 1.2 或 1.3。明文运行要求所有 TLS 计数均为零或为空。

## 脚本

`engine-load-p07.py` 和 `engine-ws-p10.py` 共用 `scripts/engine_gate.py`。`mock_session` 启动 Mock、核对其回环地址并创建管理接口访问器。`mock_counts` 最多等待 5 秒，让请求或连接结束。每个配置的运行成为一个函数，明文配置和 TLS 配置调用同一个函数，只差 Mock 的地址、访问器和根证书。

P07 新增分组 `https`，含 echo 负载和订单链路两个配置；P10 新增分组 `tls`，含一个连接与消息配置。它们在一个以 `-tls` 启动的 Mock 上运行。运行记录带 `tls`，报告带 `tls_engine` 说明所用的引擎二进制。

## 引擎二进制

`engines/tools.lock.json` 锁定的 k6 2.4.0 官方 macOS 二进制由 Go 1.26.11 构建，在 macOS 上不读 `SSL_CERT_FILE`，只认钥匙串里的根证书，因此无法信任 Mock 的一次性根证书。往钥匙串里写入信任会改动用户的系统，不采用；`--insecure-skip-tls-verify` 违背本切片的前提，也不采用。

macOS 上运行 `scripts/build-k6-go127.sh` 后，TLS 配置使用 `.local/bin/go1.27/k6`。脚本优先使用本机 Go 1.27.5，缺少时使用同版本 Docker 镜像。它核对 k6 v2.4.0 标签指向的完整提交与官方二进制一致（`dd9395906d`），按当前 CPU 架构构建。Linux 上的 TLS 配置和所有明文配置使用锁定的官方二进制。报告的 `tls_engine` 字段记录实际的引擎版本和相对路径。
