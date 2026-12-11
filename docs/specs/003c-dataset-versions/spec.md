# P04 本地组合版本

操作者通过 pts-dataset --store FILE publish MANIFEST 上传基准文件及关系文件。路径相对清单，base 和 inputs 中的每项指定 path、definition，inputs 的每项另有 relation。dataset_id 和 version 指定组合输出。文件按 S003 的大小、列及关系契约解析。仅受信任的本地操作者可访问私有存储。

组合 JSONL 与 schema 在一次 SQLite 事务中发布。项目、数据集和版本唯一，相同引用重试成功，冲突拒绝。read PROJECT DATASET VERSION 从持久存储重建并校验版本，返回元数据及脱敏预览。

验收清单：独立进程发布与读取、相同内容重试、冲突后保留旧值、项目隔离、无效输入不产生版本。整栈 UI 与执行配置另行验收。

在包含清单和数据文件的私有目录内执行。每个清单最多 1 MiB，所有输入文件合计最多 10 MiB，输出沿用解析器上限。

```json
{"dataset_id":"orders","version":1,"base":{"path":"accounts.csv","definition":{"project_id":"demo","dataset_id":"accounts","version":1,"format":"csv","columns":[{"name":"account"}]}},"inputs":[{"path":"symbols.jsonl","definition":{"project_id":"demo","dataset_id":"symbols","version":1,"format":"jsonl","columns":[{"name":"symbol"}]},"relation":{"columns":["symbol"]}}]}
```

```sh
uv run --locked pts-dataset --store versions.db publish manifest.json
uv run --locked pts-dataset --store versions.db read demo orders 1
```
