# Runner 客户端证书部署

签发管理员先在租约账本预置 node ID，并通过受信渠道核验 CSR 的来源和节点归属。控制 Gateway 和遥测 Gateway 各自使用已有的服务端 TLS 证书。以下命令在不同主机执行时，仅在主机间传递 CSR、公开证书和节点绑定。

## 生成和签发

在 Runner 主机生成私钥及 CSR。每个节点使用独立私钥，轮换时使用新文件名。

```sh
umask 077
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -subj '/CN=runner' -keyout runner.key -out runner.csr
```

在部署管理员的签发机使用专用的自签名 Runner CA。首次创建 CA 时可使用以下 OpenSSL 命令。CA 私钥仅保存在访问受限的签发机；已有 CA 时直接使用受控存放位置中的证书和 PEM 私钥。

```sh
umask 077
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -subj '/CN=PTS Runner CA' -days 365 \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout runner-ca.key -out runner-ca.pem
```

在与仓库 `.go-version` 一致的 Go 环境构建签发命令，再将二进制放到签发机的工作目录。

```sh
cd poc/native-executor
go build -trimpath -o runner-issue ./cmd/runner-issue
```

在包含 CA 文件和已批准 CSR 的签发工作目录运行以下命令，用 `jq` 提取证书和指纹绑定。CA 密钥文件须采用未加密的 PEM 格式，由签发机的存储和文件权限保护。

```sh
./runner-issue --ca-cert runner-ca.pem --ca-key runner-ca.key \
  --csr runner.csr --node runner-01 --valid-days 7 > issuance.json &&
  jq -er '.certificate_pem' issuance.json > runner.pem &&
  jq -e '.certificate_nodes' issuance.json > runner-binding.json
```

将 `runner.pem` 交给对应 Runner，与其本机私钥配对。控制和遥测客户端继续使用受信的 **Gateway 服务端 CA** 校验服务端。给两个 Gateway 的 `--runner-ca` 指向公开的 `runner-ca.pem`，并把 `runner-binding.json` 中的条目加入两端 `--certificate-nodes` 使用的指纹映射。保留其他 Runner 的条目，核对同一指纹未被映射到不同节点；配置文件更新后重启服务，再验证 Runner 注册和遥测上传。

## 轮换和移除

先为同一 node ID 添加新指纹，部署到两种 Gateway 的所有实例，再切换 Runner 的证书和私钥并验证重连。确认切换后从所有实例的绑定配置移除旧指纹并重启，断开使用旧证书的现有长连接。凭据泄露时立即执行移除步骤。升级或重启控制流期间，继续依赖 Runner 本地租约 TTL；切换前结束需要保留的活动任务。
