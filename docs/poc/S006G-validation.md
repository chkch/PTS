# S006-G Linux 密度探索与交付批次验证

本轮基于 `9dd5dd5`，先盘点交付缺口并重排 25 项任务，再实现 D01–D03。D04 已完成 1k 明文重复验证，TLS 建连未达标，完整 S03 技术出口尚未通过。后续任务与依赖见[滚动计划](../plans/delivery-readiness.md)。

## 环境与实现

Linux x86_64，共享 cgroup 配额 2 CPU、8 GiB，CPU 亲和性通常为 3 个逻辑核，FD 软/硬上限 16,384，IPv4 临时端口 32768–60999。真实 k6 2.4.0，沿用已验证的 Go WS Mock。同一内核运行引擎和 Mock，本轮结果只作为探索，不替代独立 Runner/目标的 S03、Mac 或 Scale 验收。

- 新 `WsDensitySpec` 只允许 1k/5k/10k、500/1000/2000 每秒建连；原 `WsSpec` 仍拒绝超过 1000 连接，不改正式预算/启动授权。
- 固定 20s 心跳，复用原脚本、原始样本收集、摘要与独立 Mock 计数判定。额外要求采样观察到全部并发连接、FD/RSS 证据齐全及至少两轮心跳。
- 预留 512 FD/临时端口及内存余量；cgroup 内存达到上限的 75%、采样故障或满连接下 CPU 使用达到配额的 90% 连续 5s 时取消。正常回收引擎进程组，保留失败报告。
- 修复 Linux 内核缺少 `/proc/.../children` 时的子进程发现，新增真实子进程回归。源码与二进制清单覆盖未提交文件，避免只用 `git diff HEAD` 漏掉新增模块。
- 每档失败即退出，不自动重试到通过，也不提高判定容差。单次通过只是筛查，三次通过才记该配置可重复。

## 增量与批次测试

| 任务/范围 | 实际验证 | 结果 |
|---|---|---|
| D01 文档与测试入口 | README/计划/spec 本地链接核对，空 TESTS 拒绝，CLI help | 309 个本地链接初次通过；最终交付再检查新增链接；缺选择返回 2 |
| D02 密度配置 | 新模块缺失的 Red，再实现配置/编译/配额隔离/错误边界 | 23 项 Green |
| D03 资源与 CLI | CPU 保护新增验收先 Red 后 Green；真实子进程发现先 Red 后 Green；中止、证据缺失、失败止升档、哈希持久化 | 最终 36 项新增用例通过 |
| D01–D03 完成后扩大相关范围 | WS、密度、CLI、进程、负载、指标契约 | 239 项通过，约 5s |
| 批次真实引擎增量 | `PTS_TEST_LOCAL_ENGINES=1 ... tests/integration/test_engine_gates.py` | 3 项通过，13.64s |
| 静态/打包 | Ruff、格式、`uv build` | 通过，wheel/sdist 均生成 |

没有在每个任务重复全量、PG、CH、浏览器或 P07/P10 矩阵。上轮 1169 项、HTTP 18 档和 WS 21 档属于先前提交的证据，不冒充本轮重跑。仅在批次合并时触发仓库现有 CI，远端结果以对应提交的 Actions 为准，不用本地子集代替。

## 真实密度探索

所有配置为 1000 连接、500/s 建连、1000 msg/s、45s 持续段。最终独立运行期间不并行回归测试。每次使用全新 Mock 和命名空间。

| 配置 | 结论 | Mock 建连秒桶 | 实测 msg/s | 发送 = 应答 | Ping = Pong | 采样峰值 FD / RSS |
|---|---|---|---|---|---|---|
| 明文重复 1 | PASS | 501 / 499 | 997.28 | 44954 | 2000 | 1007 / 484,675,584 B |
| 明文重复 2 | PASS | 501 / 499 | 998.54 | 44942 | 2000 | 1007 / 499,396,608 B |
| 明文重复 3 | PASS | 501 / 499 | 999.18 | 44962 | 2000 | 1007 / 485,527,552 B |
| TLS 筛查 | FAIL / CONNECT_RATE | 327 / 313 / 360 | 999.31 | 43850 | 2000 | 1007 / 482,988,032 B |

TLS 的发送/应答、心跳和稳态速率正常，但建连比目标慢，不能报告通过。观察到 33 个 cgroup 限流周期、约 0.939s 限流时间；这些数据提示需要隔离资源复现，不能据此唯一归因给 CPU、k6 或 Mock。没有为了得到通过结果降低目标或放宽容差。

早期三次诊断同样保留：首次未取得进程 FD/RSS 判为 INCONCLUSIVE；兼容修复后一次建连桶为 500/392/108 判为 FAIL；一次亲和性诊断与回归测试在启动期重叠，只作诊断，不用于容量结论。最终三次明文与 TLS 单档另开独立运行。

本轮没有运行 5k/10k、1000/2000 每秒建连、独立消息速率扫描，也没有 TLS 三次成功重复。`s03_complete` 与 `scale_certified` 均为 false。根据基线第 16 章，后续产品化技术入口仍阻塞在完整 S03，不能以代码测试通过解除。

## 复现与证据

```bash
make test-task TESTS='tests/unit/test_engine_density.py'
make test-task TESTS='tests/unit/test_engine_density_cli.py'
make test-batch TESTS='tests/unit/test_engine_ws.py tests/unit/test_engine_density.py tests/unit/test_engine_density_cli.py tests/unit/test_engine_process.py tests/unit/test_engine_load.py tests/unit/test_metrics_contract.py'
PTS_TEST_LOCAL_ENGINES=1 uv run --locked pytest -q tests/integration/test_engine_gates.py

# 已有 smoke-tools、mock-build 后，不重复安装/构建。
uv run --locked python scripts/engine-ws-density.py --connections 1000 --connect-rate 500 --repeats 3 --tls plain
uv run --locked python scripts/engine-ws-density.py --connections 1000 --connect-rate 500 --repeats 1 --tls tls
```

[机器结果索引](S006G-results.json)保存七次运行摘要、资源及原始报告 SHA-256。完整原始样本、脚本、摘要、资源时间序列、运行报告、源码/二进制清单和每轮 SHA256SUMS 保存在本次工作区 `.local/poc/ws-density-*`，交付归档为 `/workspace/PTS-delivery-validation.zip`。路径仅为本次工作区位置，不承诺 GitHub 存储该归档。执行日志位于 `.local/delivery/`。证据校验结果随交付包提供。

恢复实施需要先提供独立 Linux Runner 与 Mock 主机，复现并定位 TLS 建连瓶颈。基线的每 Worker 8 vCPU/16 GiB、FD≥65536 为资源规划起点，仍须实测；随后补齐完整 D04，再进入 D05。Mac M4、ARM64、跨主机/混合部署、100k/24h 与独立成员 UX 各自保留未验收状态。
