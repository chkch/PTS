# S005-M 设计

Runner 在独立进程组中启动 `lease-supervisor`。监督程序在同一进程组启动可信任务，启动与退出结果通过报告管道返回 Runner。另一管道的写端只由 Runner 持有；崩溃使监督程序读到 EOF。监督程序向所属进程组发送 TERM，宽限后发送 KILL，包括自己。成功的启动报告表示引擎子进程已经启动。自然退出时先写退出码，再清理私有组；Runner 等待监督进程退出后读取报告。

两个管道均不交给任务。Runner 的原 TTL/取消逻辑继续按同一私有组发信号；启动握手使用有界截止时间。Runner 重启后的 Executor 仍按原语义对缺乏证据的任务返回未知。进程组是可信执行边界，主机故障和监督程序同时被终止的场景由部署级隔离负责。

在 `poc/native-executor` 中构建 `go build -o /path/to/lease-supervisor ./cmd/lease-supervisor`，并通过 `NewSupervised(root, supervisorPath)` 启用。监督程序路径须由 Runner 部署配置从受信二进制提供。
