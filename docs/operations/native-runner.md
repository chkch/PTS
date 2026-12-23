# 预置 Native HTTP Runner

从仓库根目录以 Go1.27.5执行 `make runner-build`，得到 `.local/bin/pts-runner`、同版本 `lease-supervisor` 和离线 `runner-issue`。本入口执行可信、有限的HTTP计划，不能运行用户提交的任意程序。容器隔离及一行安装属于D15。

运维先沿用离线CA流程批准节点证书，在PG登记Runner/宿主预算；配置各项目的放置和精确计划审批。然后启动现有Outbox Worker和mTLS Gateway：

```
python -m pts_platform.runner_command_worker
python -m pts_platform.runner_gateway --listen 127.0.0.1:50051 \
  --server-key /private/server.key --server-chain /private/server.pem \
  --runner-ca /private/runner-ca.pem --certificate-nodes /private/certificate-nodes.json \
  --enable-formal-plans --published-http-nodes /private/http-nodes.json
```

两进程需要相同 `PTS_POSTGRES_DSN`、`PTS_PROJECT_MEMBERS_FILE`。`http-nodes.json`为显式允许已发布HTTP任务的证书节点ID数组，例如 `["runner-http-1"]`，配置上限64KiB，拒绝重复键/重复节点。默认没有生产已发布节点。原测试节点参数仅供既有测试，不作为生产启用开关。

Runner需要安装相同版本pts-platform Python包，并提供 `PTS_RUNNER_DATASET_DSN` 以读取固定数据版本；凭据通过部署Secret注入，不写入配置Git。运行 `pts-runner --config /private/runner.json`，JSON示例（所有路径替换为本机绝对路径）：

```json
{
  "node_id": "runner-http-1",
  "node_name": "http-worker-1",
  "gateway": "control.example.test:50051",
  "server_name": "control.example.test",
  "server_ca": "/private/gateway-ca.pem",
  "certificate": "/private/runner.pem",
  "key": "/private/runner.key",
  "root": "/private/executions",
  "supervisor": "/opt/pts/lease-supervisor",
  "python": "/opt/pts/.venv/bin/python",
  "published_http": true,
  "runtime_secrets": false,
  "telemetry_endpoint": "control.example.test:50052",
  "telemetry_server_name": "control.example.test",
  "targets": {"https://api.example.test": ["192.0.2.10:443"]}
}
```

示例IP仅作文档占位，必须替换为运维批准且可解析的实际非生产目标。域名在每次拨号重新解析，所有返回地址均须位于该origin的固定数字IP/端口集合；再调用Gateway核对证书节点、命令、fencing token、原计划摘要、当前角色/审批和有效租约。保留TLS验证，拒绝重定向。配置不接受重复/未知字段、相对可执行路径、开放权限私钥或通配端点。配置本身不批准目标请求。

`published_http`缺省false，沿用旧有限未发布计划模式。生产已发布HTTP节点使用独立 `FollowPublishedPreparedPlans`，声明原有发布能力并要求Gateway显式启用；旧 `FollowPreparedPlans` 仍不接受生产发布请求。建议给两种工作负载预置不同节点，避免把不兼容计划发到同一消费者。

保留root跨进程重启，已领取fence不再次执行；断线后退避重连，每次先对账。Supervisor提供独立进程组与硬TTL。SIGTERM/SIGINT关闭当前工作并等待清理，清理未确认时非零退出。运行错误只输出固定码，不打印DSN、证书、Header或响应。当前已完成J02及J03 M01：真实请求观察保存在root/metrics.sqlite，未上传的队列需保留。配置telemetry_endpoint后自动管理独立mTLS上传器，ACK后才清除本地批次，关闭或网络故障时保留队列供重启补传；telemetry_server_name缺省沿用server_name。未配置endpoint只保存队列。正式runtime的 /api/v1/projects/{project}/runs/{run}/result 已提供当前执行结果及完整性判定；PASS只表示该有限任务正常执行。未配置报告的旧ASGI入口仍pending。整体J04尚待交付。Secret和高级鉴权也尚未进入本正式Runner入口。

## 正式Secret任务

默认关闭。平台placement需显式设置secret_execution=true，平台及Gateway通过PTS_SECRETS_FILE配置同一受保护清单。Gateway另加 --runtime-secret-nodes /private/secret-nodes.json，节点必须属于 --published-http-nodes。只有这些证书节点能够为原有效发布命令解析引用。Runner把runtime_secrets设true并与匹配的Supervisor/Python版本成对部署；不需要Secret文件或额外控制面PG凭据。值由Gateway逐请求通过mTLS返回，随后仍按原目标进行逐连接复检。未声明能力不接收Secret任务，不会降级发送占位符。

平台预留前会校验权限和值可用性；发流前仍会重查。停用身份、撤回角色/审批、移除固定Secret后，下一次取值被拒绝。已经取得许可的在途请求可完成。最多64个不同引用/128个敏感头，版本为正int64，控制请求不超过16KiB；大配置明确拒绝。每个值最多8192 UTF-8字节。文件权限、不可覆盖旧版本及条目结构沿用[D07](../specs/runtime-access/spec.md)。过程与实测见[M04](../poc/D08-secret-validation.md)。

串行步骤授权的预备接口可由 Gateway `--serial-step-nodes nodes.json` 显式启用，节点须已在 `--published-http-nodes` 且启用正式计划。该选项只开放对服务端已暂存身份的重检 RPC，不会让现有单任务 CLI 自动执行串行场景。当前不能用它替代后续串行运行入口。
