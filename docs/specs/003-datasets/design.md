# S003-A 设计

源码位于 datasets。DatasetDefinition 是显式 schema，DatasetLimits 是可信服务端上限，只允许收紧。parse_dataset(raw bytes, definition, limits) 先做大小/编码校验，再 CSV/逐行 JSONL 解码及列类型校验；全部通过才返回 ParsedDataset。错误为固定 code、逻辑数据行号/列名，不保存原始单元值或 decoder 异常正文。

DatasetRef = project_id/dataset_id/version/content_sha256/schema_sha256。DatasetMetadata 包含格式、大小、行数及列定义；ParsedDataset.rows 为冻结 tuple-of-tuples，禁止在模型 dump 中返回，repr 隐藏。Worker 显式取得原始行，仅将数据注入 runtime，不持久化明文请求。

Planner 排序明确的 ShardDemand，连续分配行段并返回 next_cursor；无需每请求访问数据库。本次是计划，不是 allocation lease：正式领取必须在 PG 锁定 run+dataset cursor，校验 idempotency/payload 并原子保存计划/cursor。不得信任 Worker 自报 cursor；不得用进程内锁替代跨 Scheduler 并发事务。

RowReader 从验证的 ParsedDataset 和 Allocation 构造，要求 ref 和范围一致；只在本分片内递增，返回含 global row index 的 RuntimeRow。unique/reusable 与 exhaustion 是 discriminated policy 语义，unique+recycle 直接拒绝。状态在 Reader 实例内，重建 Reader 不防重放，故障恢复必须等待后续持久化 checkpoint/账户 lease 设计，不能把已消费账号直接再分配。

不安装新依赖，复用根 uv.lock。CSV 不修改进程全局 field_size_limit；单元硬上限 64KiB 低于 Python 默认解析上限。10MiB 初版采用有界内存解析，大文件/流式上传需独立存储设计。
