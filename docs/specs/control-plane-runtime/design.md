# D06 设计

新增 runtime 配置/依赖检查/ASGI 工厂和 CLI，复用 control_plane 工厂。旧工厂增加可选环境映射注入，默认仍使用 os.environ，新入口以同一 PG DSN 绑定数据和成员目录，拒绝冲突的旧环境变量。

规范 Alembic 迁移目录移入 Python 包，根 alembic.ini 继续指向同一目录。显式迁移命令通过 Alembic Config.attributes 传递 DSN，原有环境变量入口继续兼容，不修改用户环境来执行迁移。已发布的 revision 和升级 SQL 不变；wheel/sdist 安装后也能定位迁移。

同步的 PG/CH 探测在 FastAPI 线程池执行，不阻塞事件循环。PG probe 设置有限连接/语句超时，CH 使用有限连接/收发超时并关闭客户端。健康仅返回组件状态；异常正文不回传。启动检查失败时仅记录固定类别，依赖恢复后 readiness 可恢复。

运行不自动迁移；迁移 CLI 执行 PG head 和现有 CH 初始化，随后检查实际结构。两种数据库没有跨库原子事务，失败需非零退出，修复后可幂等重试，不声称整体回滚。多实例部署的迁移串行与备份流程由后续 D17 完成。
