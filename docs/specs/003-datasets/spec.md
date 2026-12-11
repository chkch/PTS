# S003-A：参数文件与唯一行段

来源：V1.2 §4.2、§5、§11，FR04；为 P04 提供核心契约，不能替代分布式/引擎 POC。

## 范围

本切片按三个 TDD 循环实现：文件校验与不可变元数据；限量脱敏预览；确定性唯一分片计划与本地读取/耗尽。最后以真实本地 HTTP 夹具验证参数类型可传入 S002。

支持 UTF-8 CSV（允许 BOM）、UTF-8 JSONL（不接受 BOM），显式列名/顺序/类型/nullable/sensitive。CSV 列名须与 schema 顺序一致；JSONL 每行是对象、键集合完全相同，顺序无关。类型 string/integer/number/boolean；CSV 按列转换，JSONL 使用实际类型，bool 不能当 int。空字符串/null/CSV 空单元视为空值，仅 nullable 列允许。字符串不隐式 strip；数字和布尔文本按严格格式，不接收 NaN/Infinity 或任意真值转换。禁止重复列名/JSON 键、空数据、行宽不一致和空 JSONL 行。

初始硬上限：10MiB 原始文件、100000 行、128 列、每单元 64KiB，服务端策略可收紧。哈希基于原始 bytes；schema 的类型/隐私配置另有 digest，二者一同进入 DatasetRef，防止同一文件被不同 schema 解析却视为同一执行资产。原始行只驻内存并隐藏于 repr/模型序列化，公开元数据不返回原始值。文件落盘、上传/API、加密存储和版本数据库不在本切片。

预览最多 20 行、默认 5 行，不消耗正式行段；默认列敏感，显式 nonsensitive 可展示，常见 password/token/secret/api_key/authorization/cookie 列无论标记均遮盖。预览返回副本，不能反向修改数据。

分片 planner 为纯函数，按稳定 shard_id 顺序分配不交叠的半开区间 [start,end)，绑定 project/run/DatasetRef，返回 next_cursor。容量不足整批拒绝，不截断、不重复、不回收。start_cursor 必须来自后续 PG 锁定事务；重复调用 planner 不等于持久化分配或防并发。Reader 只能访问自己的范围，按全局行号顺序读取；unique 禁止 recycle。reusable 模式可显式 recycle，stop_chain/stop_run 耗尽抛出带动作的 DATASET_EXHAUSTED。账户/VU lease 及失败回收、随机/join/多文件、持久化/并发安排后续。

## 验收条件

| AC | 行为 | 测试前缀 |
|---|---|---|
| D01 | CSV BOM/引号/换行、JSONL 键顺序及严格类型，nullable 与原始 SHA256/schema digest | test_parse / test_metadata |
| D02 | 非法编码/格式/列/重复键/空值/行宽/类型/超限拒绝，错误不回显数据 | test_invalid / test_limit |
| D03 | 原始行不可变，不从 repr/metadata/dump 泄露；预览限量、遮盖、独立副本 | test_preview / test_privacy |
| D04 | 多 shard 的全局范围无重叠、接续 cursor、绑定版本与项目，容量不足原子拒绝 | test_plan |
| D05 | Reader 不越界，耗尽动作正确，unique 禁 recycle，重用须显式声明 | test_reader |
| D06 | 行参数传入 HTTP 渲染后保留 JSON 类型与 URL 编码，本地受控真实请求正确 | integration contract |

未知字段、错误 schema/范围类型均 fail closed。默认运行独立样本调试，当前 preview 是无状态副本；不把在测试中使用的 RowReader 当作已实现的正式调试配额管理。
