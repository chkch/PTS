# D04 单机补测与 D05 Runner 迁移验证

用户明确目前仅一台云主机，同机可验证则执行，不具备条件的测试跳过。本批基于 `a928be4`，不等待独立双主机环境进行目录整理和单机验证。完整 S03、跨主机停流和 Scale 认证仍未通过。

## 同机新增测试

| 增量配置 | 结果 | 实际消息速率 | 发送 = 应答 | Ping = Pong | 采样峰值 FD |
|---|---|---|---|---|---|
| 5k 明文、500/s 建连、1000 msg/s 首轮 | PASS | 999.80 | 44992 | 10000 | 5007 |
| 同配置重复轮 | FAIL / CONNECT_RATE | 997.76 | 44914 | 10000 | 5007 |
| 1k 明文、500/s 建连、100 msg/s | PASS | 99.97 | 3583 | 2000 | 1007 |

5k 首轮的每秒建连桶为 496/504/501/498/501/498/502/500/500/500；重复轮为 571/499/500/500/500/500/500/500/482/448，超出原容差。消息和心跳完整不代表建连速率达标，不能将一次成功视为可重复容量。重复轮失败后停止剩余重复和 10k 升档；不提高 1000/2000 每秒建连，也不重复此前已失败的 TLS 高速建连试验。

原 1k、1000 msg/s 三次通过与新增 100 msg/s 单档构成固定连接数下的消息速率对照；只表明这两个配置在同机 Mock 下具备独立控制，不是业务负载容量承诺。新增原始报告摘要和哈希见[单机机器结果](S006G-single-host.json)。

明确跳过：双主机部署、集群扩展、指定 Mac M4/ARM64、100k/24h 等当前不具备条件的验收，状态为 SKIPPED_ENV / 未验收。10k 和更快建连因较低档未稳定通过而未运行，属于停止升档，不能混同环境跳过或通过。

## D05 实现与验证

- 将旧 `poc/native-executor` 的 31 个文件迁至唯一正式目录 `runner/`；实验 Mock 保留在 `poc/mock-services`。更新 Make、Go import、module、Python 部署 fixture 和当前操作文档；历史验证/评审记录保留当时路径。
- proto go_package 改为 `github.com/chkch/PTS/runner/runnerpb`，使用原 protoc 35.1、protoc-gen-go 1.36.10、protoc-gen-go-grpc 1.6.0 重新生成绑定，不升级依赖。
- 对完整 FileDescriptorProto 仅去掉 go_package 后，迁移前后 SHA-256 均为 `dbee881b7acbb8996a413f0cd44c928bf0bf4ec155ca03de94eb0d9bd25723c6`。字段号、消息/RPC、流式标志和其他描述信息没有变化。
- Go 竞态回归有 64 个含子用例通过；3 个顶层子进程 fixture 按设计跳过，由父测试/部署用例在特定环境下调用。`go vet` 和两个 CLI 构建通过。
- 针对构建路径的真实 PostgreSQL/mTLS/Native TTL 停流和已发布快照工作负载增量验证 7 项通过，67.11s。使用专用临时数据库和登录角色，验证后删除角色、数据库及凭据文件，关闭本任务启动的 PG，不触及已有业务数据。
- D04/D05 相关任务完成后扩大到原生计划、证据预检、执行授权和参数控制面，Python 99 项通过，7.68s。Ruff/格式和 wheel/sdist 构建通过。未重复无关的 P07/P10 全矩阵、CH、浏览器和全量本地回归。

迁移没有新增通用 Runner 启动服务或用户执行 API，不放开目标/租约/审批约束。下一任务是 D06 应用配置、健康和启动迁移检查；真实目标仍须明确配置和授权。

## 复现入口与证据

```bash
make native-test GO_BIN=/path/to/go
cd runner
go build ./cmd/lease-supervisor ./cmd/runner-issue
go vet ./...
```

Python 增量命令选择：

```bash
PTS_TEST_POSTGRES_DSN=... PTS_TEST_GO=/path/to/go uv run --locked pytest -q \
  tests/integration/test_postgres_leases.py::test_native_deployment_stops_and_reconciles \
  tests/integration/test_dataset_postgres.py::test_published_snapshot_follow_prepared_plans
make test-batch TESTS='tests/unit/test_native_plan.py tests/unit/test_runner_evidence_preflight.py tests/integration/test_execution_authorization.py tests/integration/test_dataset_control_plane.py'
```

命令中 DSN 由测试环境提供，归档不包含临时凭据。日志、描述符摘要、三次新增密度试验的原始脚本/样本/资源/哈希清单位于本任务工作区 `.local/delivery` 与 `.local/poc/ws-density-*`，归档为 `/workspace/PTS-single-host-validation.zip`。本轮 GitHub Actions 只在批次提交后统一运行，实际状态另以对应提交的工作流为准；未完成或运行器不可用不记为通过。
