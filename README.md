# PTS — AI Performance Studio

需求基线：[AI-Performance-Platform-V1.2.md](AI-Performance-Platform-V1.2.md)（2026-12-15 修订确认，评审见[方案合理性评审](docs/reviews/V1.2-solution-review_2026-12-15.md)，第二轮修订见[竞品调研与差距对比](docs/reviews/competitor-benchmark_2026-12-15.md)）。实施路线见 [计划与任务](docs/plans/V1.2-implementation.md)，需求与验收状态见 [追踪矩阵](docs/plans/V1.2-traceability.md)。

本项目按切片交付，尚未成为完整的压测平台。进度不在本文件维护：验收状态以追踪矩阵为准，最新交付记录见 [loop 检查点](docs/plans/loop-state.md)。后续按 SDD 规格 → 设计 → 任务 → TDD Red/Green/Refactor 逐个切片交付。

最新交付缺口、依赖及分批执行顺序见[交付盘点与滚动计划](docs/plans/delivery-readiness.md)。该计划区分 HTTP 首发、基础版、完整 V1.2 与 Scale 认证。

## 开发与验证

需要 Python 3.12、uv（当前验证 0.13.9）、GNU Make。无需 Docker、模型凭据或被测服务。

```bash
make bootstrap   # 按 uv.lock 安装依赖到 .venv
make check       # Ruff 静态/格式检查 + pytest
uv build         # 构建 wheel / sdist
```

任务期间只运行受影响用例，一批相关任务完成后再扩大范围。两个入口必须显式指定 TESTS；全量 `make check` 留到公共契约变更或发布候选。

```bash
make test-task TESTS='tests/unit/test_engine_density.py'
make test-batch TESTS='tests/unit/test_engine_ws.py tests/unit/test_engine_density.py'
```

uv 缓存默认保存在项目 `.local/uv-cache`，不进入 Git，可通过 `UV_CACHE_DIR` 覆盖。`dev`、`health`、`db-migrate` 已有真实运行入口；Compose/infra-up 与安装到压测报告的闭环仍待后续交付。

## 启动单进程控制面

安装 wheel 或执行 `make bootstrap` 后可使用 `pts-platform`。先配置 PG/CH DSN 和既有成员或服务账号文件，再显式迁移、检查和启动：

```bash
make db-migrate   # 等价于 pts-platform migrate；显式写入 PG/CH
make health       # 等价于 pts-platform check；配置/依赖不就绪时非零退出
make dev          # 等价于 pts-platform serve；不自动迁移
```

配置、健康响应和轮换方式见[单进程部署说明](docs/operations/single-process.md)。默认监听 `127.0.0.1:3000`；存活为 `/health/live`，就绪为 `/health/ready`。启动时要求实际 PG 迁移与包内版本一致、PG 控制面表和 CH 指标表兼容，失败则拒绝启动；运行中依赖故障使就绪返回 503。此入口提供已有授权资产/参数 API，不启动 Runner 或完整任务闭环，也不代替 Lite/Scale 验收。

## 使用资源估算模块

```python
from pts_platform.preflight.models import ResourceState, RunRequest
from pts_platform.preflight.service import estimate_resources

request = RunRequest.model_validate(request_payload)
state = ResourceState.model_validate(server_authenticated_snapshot)
result = estimate_resources(request, state)
print(result.model_dump_json())
```

完整输入契约和验收条件见 [S001 spec](docs/specs/001-local-preflight/spec.md)。`ResourceState` 必须来自可信服务端资源与租约记录，不能使用用户/AI 自报的宿主容量。`allowed` 仅表示资源估算通过，**不是启动授权或租约**；正式执行还须权限、白名单、安全、引擎能力验证，并在 PG 锁定事务内重查和原子分配。

本地默认每 run 与每宿主共享 500 RPS / 1000 WS，最长 1800 秒，环境上限只能收紧。报告 CPU 毫核、内存 bytes、请求/秒、连接数和任务数的分配后余量；拒绝时余量可为负数。极大有限速率的合计若超出浮点表示范围，以十进制字符串输出该数值，避免 JSON Infinity。

Kubernetes 执行模式为 P1，尚未实现。不能把单元测试通过当作 MAC03、Mac Local POC 或 Linux Scale POC 通过。GitHub Actions 配置 Linux/macOS Python 检查；实际运行状态以 PR 检查为准，macOS CI 也不替代用户 M4 16GB 的整栈资源验收。

## HTTP 配置与运行时准备

S002 支持固定优先级公共配置、大小写无关 Header 和 tombstone、发布版本/digest 校验、不可变快照、类型化 JSON 变量、URL 编码、运行时 SecretRef、Bearer/no-auth 与版本锁定签名器。见 [规格](docs/specs/002-http-resolution/spec.md) 和 [循环验证记录](docs/poc/S002-validation.md)。

`resolve_http` 只消费可信 profile registry/批准对象，`prepare_request` 只构造内存请求，不发流。运行时 SecretResolver 必须自行完成项目/run 授权；Signer 必须匹配冻结的版本引用。不得持久化 RuntimeRequest 的明文 headers/body；其 repr 隐藏内容。当前不支持的鉴权、hook、body 类型和完整 DSL 不会被静默转换。测试中的 loopback HTTP transport 不是正式执行入口。

持续执行流程与下一任务见 [loop 检查点](docs/plans/loop-state.md)。

## 参数文件与分片计划

S003-A 支持有界 CSV UTF-8/BOM、JSONL 的显式类型/列/空值校验，原始字节和 schema 双哈希，默认敏感的脱敏预览，以及绑定项目/run/版本的唯一行段计划。RowReader 仅访问分配范围，unique 不允许 recycle，耗尽时返回 stop_chain / stop_run 动作。见 [规格](docs/specs/003-datasets/spec.md) 和 [验证记录](docs/poc/S003-validation.md)。

公开 metadata/dump/repr 不包含 raw rows；工作进程显式读取 RuntimeRow 并通过 as_variables() 传入 S002。preview 不移动 cursor。planner 不写数据库，正式领取必须在 PG 锁定事务内校验和保存 cursor/计划；重新构建 Reader 不是故障恢复。

## HTTP Mock 与真实双引擎 smoke

S004-A 使用 Go 1.27.5、k6 2.4.0、Locust 2.48.0，单用户、有限请求，只访问自己启动的 IPv4 loopback Mock。Go 编译器须真实可用；可用 `GO_BIN=/absolute/path/to/go` 指定，不依赖系统同名工具。

```bash
make smoke-tools                 # 安装锁定的可选 Locust 和校验过 SHA256 的 k6
make mock-test                   # Go HTTP / WebSocket Mock 单测和竞态检测
make engine-smoke                # 构建 Mock，运行真实成功/失败/超时/取消
make engine-snapshot-smoke       # 校验两种引擎的快照、断言和 v2 指标
```

原始日志/摘要/报告保存在 `.local/poc/`；[本轮结果](docs/poc/S004-validation.md)含机器可读证据。CI 对 Linux/macOS 执行同类 smoke 并上传 fixture artifacts。默认 `make check` 只运行无需真实引擎的 Python 契约；两引擎是否通过以 `engine-smoke` 和相应 CI job 为准，缺工具会失败而非静默跳过。

此 harness 不提供任意目标、动态 RPS/TPS、分布式、生产 Runner 或完整平台脚本编译；超时/取消独立于性能门禁结果，缺摘要或计数不全不得报告成功。

## HTTP 和 WebSocket 本机压测

P07 覆盖固定速率、阶梯、尖峰、故障和订单链路。P10 覆盖连接和消息速率、推送、心跳、重连及故障。两组测试只访问自己启动的 127.0.0.1 Mock。每次运行都将报告和原始样本写入新的 `.local/poc/` 子目录。报告中的进程峰值内存和速率只描述当前机器上的这次运行。

```bash
make smoke-tools mock-build
# macOS 的 HTTPS 和 WSS 测试需要此步骤。优先使用本机 Go 1.27.5，缺少时使用 Docker。
if [ "$(uname -s)" = Darwin ]; then scripts/build-k6-go127.sh; fi
PTS_TEST_LOCAL_ENGINES=1 uv run --locked pytest -q tests/integration/test_engine_gates.py
make engine-load-p07
make engine-ws-p10
```

单独复测时可以给脚本传入用逗号分隔的分组名。例如以下两条命令只运行 TLS 场景。Linux 使用锁定的官方 k6。macOS 使用相同源码构建的 `.local/bin/go1.27/k6`，信任每次新生成的 Mock 根证书，无需改动系统钥匙串。

```bash
uv run --locked --group engines python scripts/engine-load-p07.py https
uv run --locked --group engines python scripts/engine-ws-p10.py tls
```

Linux 的 S03 单机 WS 密度探索使用独立配置，不修改本地 1000 连接默认配额。先跑单档，通过后再重复或升档；FD、端口、内存不足会明确拒绝，采样故障或内存/持续 CPU 饱和会中止并保留证据。原始样本、资源采样、报告及 SHA-256 清单保存在新的 `.local/poc/ws-density-*`。需要 Linux `/proc`、cgroup v2 和已安装的真实 k6、WS Mock。

```bash
# 先单档筛查；已有工具时可直接运行脚本，避免重复构建 Mock。
make engine-ws-density DENSITY_ARGS='--connections 1000 --connect-rate 500 --repeats 1 --tls plain'
# 只有较低档通过后再扩大，默认每档三次、明文和 TLS。
uv run --locked python scripts/engine-ws-density.py --connections 1000,5000,10000
```

500/1000/2000 每秒建连分别使用 `--connect-rate`；`--message-rate 100` 可固定连接数单独验证消息速率。当前入口只访问自行启动的同机回环 Mock，不作为独立主机 S03、业务容量或 Scale 认证通过的证据。详见[规格](docs/specs/006g-linux-ws-density/spec.md)。

本地身份签发、有效项目、环境审批与运行期 Secret 配置见 [D07 运行契约](docs/specs/runtime-access/spec.md)。正式 runtime 使用 PostgreSQL 审批，Secret 解析适配器需由可信执行路径绑定完整计划；正式任务闭环按 D08 实施。

D08 J01 可选公开已发布 HTTP 任务预留和状态入口见 [任务契约](docs/specs/http-jobs/spec.md)。预置Runner执行、指标补传和当前结果已分片交付；正式Secret与整体同机验收仍按D08推进，预留或ACK不表示任务成功。
