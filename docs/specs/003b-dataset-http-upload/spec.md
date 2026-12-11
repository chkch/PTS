# S003-B 参数文件 HTTP 上传

P04 控制面可挂载 FastAPI 上传路由。调用方提供可信的项目写入授权依赖、版本存储和可选 DatasetLimits。授权依赖接收路径中的 project_id，使用宿主认证和授权机制，并返回已授权的项目 ID。缺少授权或返回项目不匹配时，在读取文件正文前拒绝请求。宿主负责配置认证和权限策略。

- `PUT /projects/{project_id}/datasets/{dataset_id}/versions/{version}` 使用正整数版本。正文为原始 UTF-8 CSV 或 JSONL，Content-Type 分别为 `text/csv` 或 `application/x-ndjson`。不支持压缩正文。
- `X-Dataset-Columns` 为 JSON 数组，使用 DatasetDefinition 的列 schema。该请求头最多 32 KiB。文件按块接收，累计大小超过配置上限时返回 413，沿用领域解析器的行、列及单元格上限。
- 首次成功与相同内容和 schema 的重试均返回 200 和 DatasetMetadata，供执行配置引用固定版本。版本已被其他内容或 schema 占用时返回 409。媒体类型或 Content-Encoding 不受支持时返回 415。定义或数据校验失败时返回 422。上传中断时返回 400。错误只返回稳定错误码及可用的行号和 schema 列名。成功响应无文件行内容。
- 无效、被拒绝或中断的上传不发布版本。存储沿用 DatasetVersionStore 的不可变事务。跨副本存储、实际项目 RBAC 配置、执行配置挂接和 P04 整栈验收仍待完成。

宿主使用 `app.include_router(dataset_upload_router(store, authorize_write, limits=limits))` 挂载路由。上传时将列定义作为单行 JSON 请求头，例如 `X-Dataset-Columns: [{"name":"quantity","kind":"integer"}]`。文件正文可直接发送 `quantity\n42\n` 对应的 CSV 字节。成功响应的 `ref` 含项目、数据集、版本、内容和 schema 指纹，可传给版本存储读取精确版本。
