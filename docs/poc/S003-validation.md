# S003-A 参数文件与唯一分片验证

基线：V1.2 §4.2、§5、§11 / FR04；前置 S001/S002 已在 PR #1，当前切片单独提交依赖该分支的 PR。环境：Linux x86_64 / Python 3.12.14 / uv 0.13.9；无新依赖。

| 循环 | 首次实测 Red | 实测 Green | 行为 |
|---|---|---|---|
| 1 解析 | 44 failed / 174 passed | 218 passed | CSV BOM/引号/换行、JSONL 严格类型、空值、列/重复键、文件/行/单元上限、原始 SHA256 + schema digest |
| 2 预览 | 16 failed / 219 passed | 235 passed | 默认敏感、常见秘密列强制遮盖、限量、独立副本、无状态/不消耗、隐藏 raw rows |
| 3 分片/读取 | 17 failed / 241 passed | 258 passed | 稳定 shard 顺序、半开行段、cursor 接续、整批不足拒绝、项目/版本绑定、停止动作、unique 禁 recycle |
| 4 边界复查 | 13 failed / 260 passed | 273 passed | JSON 数值/布尔单元同样限大小，重建数据与 allocation plan 不允许错误行宽/类型/空值/重叠/间隙/版本或 run 混用 |

新增的解析、预览和 planner/reader 先以 NotImplementedError 运行验收用例，再实现 Green。边界复查先补失败用例；重构后统一 schema digest 算法，公开模型默认隐藏输入于错误文本。

`make check` 最终 **274 passed**，Ruff 静态及格式检查通过。`uv build` 成功；在 `/tmp` 隔离安装构建 wheel 后，全部 **274 tests 再次通过**。最后一个集成用例使用测试自己创建的 loopback HTTP 服务：CSV → 预览遮盖 → 唯一行段第二分片 → RuntimeRow → S002 类型化 JSON / URL 编码 / 密钥注入 / 签名 → 实际 POST，服务端校验实际参数、Bearer 和 HMAC。没有外部目标或负载测试。

## 限制

- planner 是纯计划；next_cursor 必须在未来 PG 锁定事务中读取与提交，不代表并发唯一分配已经完成。
- RowReader 是本地单实例 cursor，重新构造不防重放，不提供账户/VU lease、故障回收或持久化恢复。
- reusable+recycle 仅显式声明允许重复数据的后续获批运行可用；unique 默认禁止 recycle。
- 随机/seed、join、多文件对齐、上传/API/存储与真实引擎集成待后续；FR04 仍 IN_PROGRESS。
- 所有环境级 P04/MAC/Scale 验收仍 NOT_RUN。当前仅有领域与受控 HTTP 契约证据，不以这些测试替代真实分布式、Mac 整栈或性能结果。
