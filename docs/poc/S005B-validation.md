# S005-B 统一指标契约验证

Python 3.12.14 / Linux x86_64。先写十组指标测试，初次因缺少 `pts_platform.metrics` 模块而 Red；随后 UInt64 计数溢出、丢数标记和非法 bytes 污染封窗的测试分别观察失败，修正后全部转绿。`make check` 的 Ruff、格式及 **343 个 Python 测试**通过；`uv build` 及 Linux/macOS CI 结果以 PR checks 为准。

验证内容：固定 v1 微秒上界及 overflow；一个完成只落一个非累积桶；scheduled/sent/dropped 与跨秒 completed/success/failed/timeout 独立计数；封窗后的晚到样本拒绝并标记 incomplete；空 heartbeat、稳定 sequence 和 JSON 往返；同键重传去重、不同内容冲突、乱序与缺号、极大稀疏序号、预期分片缺失和保守 watermark；ART 由总时长/总样本求得，P95 从合并桶返回区间，overflow 无虚构上界；超出 UInt64 在修改窗口前拒绝。

这是本地 SDK/报告算术契约，不是引擎 output、Runner 批传、ClickHouse ingest 或 P17/P18 负载验收。未实现持续 1 秒原生采集、全局请求/事务关联、时钟同步、spool/ACK、CH 逻辑去重查询及真实分位误差评测。日志采样未参与精确计数。
