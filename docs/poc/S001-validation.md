# S001 验证记录

这是一份领域模块开发记录，不是 Mac Local / Linux Scale POC 验收报告。

## 环境与范围

- 来源提交：`a55fee510a49d07a9e0438df42b5e0f962656cab`（main）。
- 执行机：Linux x86_64；Python 3.12.14；uv 0.13.9；pytest 8.4.2。
- 无现有代码或额外 AGENTS.md；完整需求文件保持原样。
- 测试不启动服务、不申请真实资源、不请求任何被测目标。

## Red → Green → Refactor

1. 先定义严格不可变输入契约和 S001 验收测试，服务仅有 `raise NotImplementedError("S001 resource preflight is not implemented")`。
2. 首次 `make test` 实测摘要：

```text
collected 77 items
FAILED test_local_limits_boundary[request_rps-500-500.01]
NotImplementedError: S001 resource preflight is not implemented
32 failed, 45 passed in 0.32s
```

45 个输入契约用例通过，32 个资源行为用例因缺失实现而失败，不是依赖导入/测试收集错误。

3. 最小实现两层资源汇总及配额、能力验证后再次 `make test`：`77 passed in 0.08s`。
4. 重构和格式整理，补充极大有限速率、独立节点资源不足、三执行模式兼容、输入顺序稳定性和零流量环境边界用例。最终 `make check`：Ruff 静态与格式检查通过，`84 passed in 0.11s`。
5. `uv build`：sdist / wheel 均成功。实际读取 tar/zip 清单确认 wheel 包含领域模块，sdist 未包含 `.local` 缓存、虚拟环境或秘密配置。
6. 在 `/tmp` 通过 `uv run --isolated --no-project --with <wheel> --with pytest==8.4.2 python -m pytest <repo>/tests -q` 安装构建 wheel 并运行相同用例：`84 passed in 0.21s`，验证包可独立导入，不依赖 editable 源码路径。

GitHub Actions 已配置 Linux/macOS Python 检查，但其结果以实际 PR checks 为准。此记录只声明本机已观察到的运行结果。

## 对应行为与限制

覆盖 AC01–08，包含：本地 500 RPS / 1000 WS / 1800s 和更严环境上限、共享宿主累计预算、节点独立预算、唯一活动 run 计数、OS/arch/mode 拒绝、已保留 run 冲突、未知字段/非法数字/残缺账本拒绝、不修改输入、稳定排序和分配后余量。

尚未验证：PG 锁与真实并发租约、Runner 子进程终止、原生 Mac、容器/K8s 执行、k6/Locust、四协议 Mock、ClickHouse、AI、CI 门禁、真实负载和任何规模指标。所有 P01–28 / MAC01–10 仍为 NOT_RUN。`allowed=true` 不是运行授权；正式调用仍需完整安全校验及事务内重新分配。
