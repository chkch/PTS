# B01 项目成员授权 · P04 参数文件

沿用控制面的高熵 Bearer 凭据。运维可以为每个成员声明其在各项目中的角色。同一成员在不同项目可以持有不同角色。授权只依据已验证凭据和请求路径中的项目 ID。

| 项目角色 | 上传参数文件 | 生成固定版本执行配置 |
| --- | --- | --- |
| editor | 允许 | 允许 |
| operator | 拒绝 | 允许 |
| viewer | 拒绝 | 拒绝 |
| 无成员关系 | 拒绝 | 拒绝 |

有效凭据缺少对应项目权限时返回 403。无有效凭据或重复 Authorization 头时返回 401。两个端点均须先完成授权，再读取正文。生成执行配置还须按现有契约验证引用所属项目、内容和结构摘要。

## 部署

将 `PTS_PROJECT_MEMBERS_FILE` 指向运维维护的私有 JSON 文件，格式如下。摘要通过对 `secrets.token_urlsafe(32)` 生成的凭据计算 SHA-256 获得。

```json
[
  {
    "member_id": "qa-1",
    "token_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "project_roles": {"project-a": "editor", "project-b": "viewer"}
  }
]
```

启动时至少配置一个成员或服务账号文件。可与 `PTS_PROJECT_WRITERS_FILE` 一起使用，旧服务账号保留其项目的两项权限。凭据摘要在两份文件中不得重复，成员 ID 在成员文件内唯一。未知角色或重复 JSON 项目键会阻止启动。轮换凭据、修改角色或撤销成员后，重启全部控制面副本以加载同一份配置。

使用 PostgreSQL 管理成员角色时，按 [项目成员管理与审计](../b01-project-membership-audit/spec.md) 部署。正式执行授权由后续 B01 规格定义。
