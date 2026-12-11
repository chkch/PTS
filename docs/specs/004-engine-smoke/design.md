# S004-A 设计

Go Mock 是独立小模块，不依赖产品 API，stdout 仅输出启动地址。namespace 分开 ground truth；管理端点只返回聚合计数，不返回请求正文。慢响应使用 request context，防停止引擎后长时间挂起。Go 单测用 httptest，不证明真实引擎能力。

Python engines 模块只实现 loopback conformance harness：SmokeSpec → 能力拒绝 → 生成 native script → 监督 POSIX 子进程 → 校验原始计数摘要。k6 使用 shared-iterations=有限 N、1 VU、每轮一 HTTP 请求；Locust 使用单 HttpUser、每任务一请求和本地 counter，N 次后主动 quit。两者间隔至少 100ms。原生计数通过各引擎回调写 result.json，不由 harness 伪造。

监督器独立进程组 start_new_session=True；进程 stdout/stderr 写有界、私有工作目录内文件，不通过 shell；超时/取消清理子进程，状态 CANCELED/TIMED_OUT 优先且不伪造最终指标。任务完成要求 JSON 摘要存在且 requests==N、0<=failed<=requests，零退出且 failed=0 才为 COMPLETED。失败 HTTP 结果保留，非零退出即使有完整摘要也不得通过。

真实实验脚本启动本轮构建的 Mock，为每次执行生成独立 namespace，结果存 .local/poc（Git 忽略）；提交脱敏汇总和产物 hash，而非提交二进制/大日志。Go Runner Executor、租约、生产策略和遥测 SDK 留给后续切片，不能用本 harness 替代它们。
