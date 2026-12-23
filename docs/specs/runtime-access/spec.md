# D07 本地身份与执行配置

部署使用运维配置的本地 Bearer 身份模式。`pts-platform identity create/rotate/disable/enable/list` 接受 `--file`（默认 `PTS_PROJECT_MEMBERS_FILE`）。create 可指定 `--project`、`--role` 和含时区的 `--expires-at`。签发及轮换只在该命令输出一次 43 字符随机 token；文件仅保存 SHA-256。轮换不重新启用停用身份，已有 ID 不能复用。文件替换以同目录锁、0600 临时文件、fsync、rename 发布。运维应将父目录设为 0700，并妥善接收命令输出。

`GET /api/v1/session` 以 Bearer token 确认身份，返回 kind 与 member_id；服务账号返回 kind 和授权项目。不签发浏览器 cookie。`GET /api/v1/projects` 返回当前有效项目 ID 和角色，包含 PG 角色变更。两者均 no-store。身份清单在每次鉴权重新读取；停用、到期、轮换及角色调整在下一请求生效。身份文件损坏/丢失返回固定 503，匿名/未知/失效 token 返回 401。鉴权通过的在途请求可完成。正式执行的文件成员读取同样过滤停用/到期身份；项目数据库角色不能复活已停用身份。多副本必须挂载同一受保护清单，跨主机需分发并协调，不将本地文件锁视作分布式身份服务。密码、OIDC/SSO、找回与交互式登录页未包含在本地模式中。

项目由运维赋予管理员配置，再沿用已有项目成员 API 管理普通角色；不开放自助管理员提升。管理员可读 `GET /api/v1/projects/{id}/environments`，固定允许 DEV/SIT/UAT/PRE，PRO 不接受。`GET /api/v1/projects/{id}/environments/{env}/execution-approvals?after=<digest>` 每页100条，按摘要排序，只允许本项目管理员读取，返回 items/next_after，no-store。环境、完整 origin 集合和计划摘要共同决定授权，查询配置不会批准执行。

正式单进程 runtime 只接受 PostgreSQL 审批：先显式迁移，再执行 `pts-platform approvals <project> <inventory.json>`。inventory 是 ExecutionApproval 数组，空数组撤回该项目所有审批。先校验1MiB上限、重复键、重复条目、项目和环境，再在项目锁内原子替换；失败保留原审批，输出固定错误码，不打印 origin。运行期与准入读取同一账本，不缓存审批，沿用执行判定审计。旧 control_plane ASGI 工厂保留文件审批兼容模式；正式 runtime 拒绝同时配置 `PTS_EXECUTION_APPROVALS_FILE`，避免两套授权来源。

Secret 私有清单由 `PTS_SECRETS_FILE` 可选启用，要求同时配置成员文件。文件必须是当前用户拥有、无组/其他用户权限的普通文件，拒绝符号链接，限制1MiB。数组条目为 `project_id/environment/ref:{secret_id,version}/value`；value 不进入模型 repr/JSON。配置不随 API 返回。生产环境应由运维用 Secret volume 挂载，历史版本不得覆盖，新增值须新增 version；该适配器不提供密钥托管或磁盘加密服务。

可信执行代码以完整不可变 DatasetExecutionPlan、成员 ID、环境调用 `app.state.secret_provider.bind(...)`，取得既有 prepare_request/引擎批次接口可接受的 SecretResolver。计划自动推导项目、摘要和允许的固定引用。每次解析重新验证身份、PG 当前角色及精确审批，再读取相同项目/环境/版本的值；撤权、文件删除、存储不可用一律拒绝，错误固定为 SECRET_ACCESS_DENIED。明文仅进入临时 RuntimeRequest。没有 HTTP Secret 读取 API，不将值写入快照、租约、命令或审计。D08 M04已将此适配器接入显式启用的固定发布任务：Gateway按证书节点及原命令复检后，以独立RPC逐请求返回瞬时值。Runner不持有私有存储，默认入口仍关闭。见[正式Secret契约](../http-jobs/spec.md)；完整同机闭环以J04为准。
