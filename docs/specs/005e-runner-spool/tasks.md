# S005-E 任务

- [x] 先编写上传失败、部分 ACK、重启与配额的用例并确认 RED。
- [x] 复用指标键与上传限制，实现 SQLite 队列及可信上传入口。
- [x] 用 ClickHouse 验证提交后丢 ACK、重启补传和聚合去重。
- [x] 沿用 Linux/macOS CI 的 Python 回归及 ClickHouse 集成任务，更新 V1.2 循环检查点。
