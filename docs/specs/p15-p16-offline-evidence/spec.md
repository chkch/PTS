# P15 / P16 跨主机验收证据预检

[验收追踪](../../plans/V1.2-traceability.md)定义 P15 故障保护和 P16 停止的整栈判定条件。采集时可参照 [S005-W 的拓扑、目标侧时序和接管记录](../005w-cloud-host-simulation/tasks.md)、[S005-X 的分片隔离记录](../005x-mixed-shard-scheduling/tasks.md)及 [#52 的正式 HTTP 回归](../b01-p04-formal-runner-lifecycle/spec.md)。这些回环或单机容器记录归入 `single_host_simulation`，即使有独立容器、进程或网络命名空间。

将以下对象保存到本地 JSON 文件，填入同次验证的脱敏记录。指定非生产部署使用 `designated_deployment`，并以独立内核的 Runner 和 Gateway 所在主机为准填写主机代号。仅填写代号，原始材料由验收负责人按内部流程保管。

```json
{
  "schema_version": 1,
  "environment": null,
  "source_commit": null,
  "runner_host": null,
  "gateway_host": null,
  "topology": null,
  "authorized_target": null,
  "normal_stop": null,
  "lease_deadline_stop": null,
  "reconciliation": null,
  "old_token_isolation": null
}
```

| 字段 | 填写规则 |
| --- | --- |
| `source_commit` | 部署的完整 40 位小写 Git 提交 SHA。组件版本不同时，在拓扑记录中附上各组件的版本或镜像摘要。 |
| `runner_host`、`gateway_host` | `host-` 开头的脱敏主机代号。指定部署要求二者不同，拓扑记录须能佐证它们使用独立内核。 |
| `authorized_target` | `target-` 开头的脱敏代号，人工复核时用它对应运维授权记录和目标范围。 |
| `topology` | `ref-` 开头的证据代号。引用含组件版本、主机平台、隔离边界、控制和负载链路、场景及时间基准的记录。 |
| `normal_stop` | `ref-` 证据代号。记录正常停止命令和目标侧停止时刻，供复核是否在 5 秒内。 |
| `lease_deadline_stop` | `ref-` 证据代号。记录租约截止、独立监督停止和目标最后收流时刻，附跨主机时钟误差，供复核 TTL 上限。 |
| `reconciliation` | `ref-` 证据代号。记录重连前租约状态、重连后单次关账，以及同分片接管前后的目标侧流量时序。 |
| `old_token_isolation` | `ref-` 证据代号。记录旧 fencing token 操作被拒和后继隔离，附重启后缺少可信停流证据时的旧租约状态。 |

代号前缀后填写 1–48 个小写字母、数字或连接符，首字符须为字母或数字。清单只接收表中字段及模板中的 `schema_version`、`environment`。请勿将地址、真实主机名、连接串、原始令牌、证书私钥或原始日志放入清单。

```sh
python3 scripts/runner-evidence-preflight.py ./p15-p16-evidence.json
```

| 结果 | 退出码 | 含义 |
| --- | --- | --- |
| `READY_FOR_REVIEW` | 0 | 声明为指定部署且清单齐全，证据可交人工复核。 |
| `SIMULATION_ONLY` | 1 | 清单齐全且来源为单机模拟，仅作为对照。 |
| `INCOMPLETE` | 1 | 必填字段缺失或无效，指定部署的主机代号相同，或清单无法读取。 |

预检只读取本地 JSON，并输出固定状态和字段名。它不打开证据引用、不核验材料真伪或时序结论、不联网、不采集凭据。P15–P18 保持 `NOT_RUN`，待验收负责人在授权的指定部署取得证据后依照追踪表判定。
