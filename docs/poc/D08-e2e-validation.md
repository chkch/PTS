# D08 J04 同机独立进程闭环

仅对自建回环 Mock 验证，不构成性能、指定硬件或独立主机容量认证。D08 的有限 HTTP 单任务范围是固定已发布请求、最多 20 行参数段、单次尝试；完整串行事务、原生脚本、在线负载及历史报告分别留在 D09/D10/D12。

## 本轮新增验证

`tests/integration/test_http_job_e2e.py` 保留正常链路和遥测离线重启两例。每例新建 PG schema、CH 数据库、身份、证书及只读数据账号；结束停止所有自有子进程并移除测试角色/数据库。API、审批 CLI、Outbox Worker、Runner Gateway、Telemetry Gateway 和生产 `pts-runner` 全为独立进程，使用实际 PG/CH 与官方 Go HTTP Mock。资产上传、固定版本发布、快照读取、提交及结果读取均走真实 HTTP；没有写入合成完成记录或指标。

本机另外从已构建 wheel 安装隔离 Python 环境，全部 Python 子进程及 Runner 渲染/密封/上传器使用该解释器，以 `-I` 和仓库之外工作目录执行。依赖取自 `uv.lock` 导出的带哈希清单。Runner 只获得 `parameter_dataset_versions` 的 SELECT 权限，真实查询控制面租约表被拒绝；Secret 文件及控制面 DSN 不传给 Runner。

- 正常链路：1 例通过，30.45 秒。两行真实请求均由 Mock 摘要匹配，PG 正常耗尽并停流，CH 同步 ACK 清理队列，公开结果 `PASS / EXECUTION_COMPLETE`，完整成功数为 2。
- 离线重启：1 例通过，28.80 秒。遥测端点未启动时保留一批真实请求指标，公开结果为 `INCONCLUSIVE`；关闭 Runner 保留执行目录及队列，启动遥测后以同目录重启，原队列清空且结果变为 PASS。Mock 总请求数仍为 2，未重复执行。
- Secret 为本用例合成值。Mock 对 Authorization 的摘要校验确认运行时值正确；命令计划、PG 审计、CH payload、SQLite 和所有服务日志均检查无该值，不归档私钥或身份文件。

原始日志及脱敏结果位于 `.local/delivery/d08-e2e/`。测试环境需要 `PTS_TEST_POSTGRES_DSN`、`PTS_TEST_CLICKHOUSE_DSN` 和 `PTS_TEST_GO`；可通过 `PTS_TEST_RUNTIME_PYTHON` 指定安装产物解释器，通过 `PTS_TEST_E2E_EVIDENCE` 保存脱敏输出。测试 DNS 必须只解析到回环，否则明确跳过，不能计为通过。

## 批次验证

J03 M03/M04 与 J04 后统一扩大到相关 Python 消费方及 Go race 套件。首轮 206 例中 204 通过、2 失败，均为旧渲染结果出现空 `secret_headers` 的兼容回归。修复为仅延迟解析模式输出该字段后，直接消费方 29 例全部通过（1.24 秒）；合并去重后 206 例均有通过结果，不重跑已通过的 204 例。首轮原始失败日志保留。Go race 批次 72 项（含子例）通过，3 个仅供子进程使用的入口按设计跳过；补设安装产物 Python 后，原跳过的发布回执组及其子例共18项通过。没有重跑密度试验、长稳、浏览器或所有产品测试；其他任务尚未交付。

Ruff 全仓检查与 154 个文件格式检查通过，diff 检查通过；wheel/sdist 及三个正式 Runner 二进制、HTTP Mock 构建通过。E2E 新例已加入 ClickHouse CI，main 同步后的工作流状态以实际查询为准。
