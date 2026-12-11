# S005-J 设计

Runner 调用 `Connect` 后先发 `ready`。Gateway 从已验证的证书得到节点身份，每次从 PostgreSQL 读取一条未 ACK 的通知。空队列时每秒检查一次。发送后等指定命令 ID 的 ACK，然后用独立事务标记收到。半关闭发生于等待 ACK 期间或连接取消时，未提交的 ACK 由下次连接重放。没有新通知时由客户端取消连接结束会话。

Gateway 同时接受最多 16 条控制流，并为一元 RPC 保留工作线程。流取消时唤醒等待队列的 Handler。一个节点的重叠连接可能重复接收同一命令，原 ID 保持稳定，数据库首次 ACK 时间保持不变。

Go Runner 使用 `FollowCommands` 建立一次对账与控制流会话。调用方提供可取消上下文，并可在间隔后建立新会话。预留通知只检查本地已有任务的停流证据，关闭通知通过 `StopLease` 停止对应 fencing token；旧 attempt 的通知不作用于新 token。Go 在处理成功后 ACK，处理错误会结束会话，让下次连接重试。
