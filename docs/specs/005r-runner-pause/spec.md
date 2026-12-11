# S005-R Runner 暂停验证

复用 S005-O/Q 的 Linux Native Runner、独立监督进程、mTLS Gateway 和 PostgreSQL 部署回归。以 SIGSTOP 暂停 Runner 自身，保留监督进程、工作负载、子进程和 Gateway 的运行条件，以 SIGCONT 恢复同一 Runner。

| ID | 验收条件 |
|---|---|
| R01 | 首发预留已 ACK，工作负载和子进程已启动。确认 Runner 已进入暂停状态，在暂停期间采样并记录原租约截止时及截止后 500 毫秒的进程状态。 |
| R02 | 即使原租约已到期，暂停期间账本仍保留旧租约，拒绝同分片的替代 attempt，且关闭事件尚未产生。 |
| R03 | 恢复 Runner 后，验证工作负载和子进程已停止，同一 Runner 完成对账，旧租约只产生一条关闭事件，替代 attempt 获得更高 fencing token。 |

截止后的存活进程是 P16 的缺口。此轮用于量化现有部署边界，P15–P16 整栈验收状态仍为 `NOT_RUN`。
