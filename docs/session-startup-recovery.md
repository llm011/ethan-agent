# 会话启动恢复 / Session startup recovery

## 故障与边界

原 `SessionStore.init()` 无条件执行两条 `running → interrupted` UPDATE。
heartbeat 的 `_rotate_session_dbs()` 每次为维护打开独立连接，因而会误标另一连接正在运行的消息和后台任务；新连接不等于进程重启。
真实临时 SQLite 双连接回归在旧实现下失败，维护连接初始化后读到 `interrupted`。
这确证代码路径，不声称已读取/确诊 12/7 16:00:27 的具体生产会话或部署修复。

## 设计

- `init()` 保持无参数调用兼容，只连接、建表及迁移；同一健康连接重复 init 不重建。
- `get_session_store()` 懒初始化和断线重建均不会恢复记录。
- `SessionRecoveryMixin.recover_interrupted_runs()` 是显式启动操作，初始化后调用；在同一事务中恢复 messages 与 background_tasks，仅命中 `running`，后台任务填 `ended_at`。保留正文、部分结果、检查点及所有既有终态。
- 同一 store 成功恢复后重复调用为 no-op；失败回滚且向上抛出，不允许半恢复后静默启动，可重试。
- API `lifespan` 在任何渠道监听、心跳或调度器启动前 await `recover_sessions_on_startup()`；遍历配置用户（默认 `""` 也包括），按 ContextVar 解析各自数据库并去重用户。每个启动使用独立短连接，完成后关闭，ContextVar 在成功/异常时均复原。
- 实际接线为 `ethan/interface/api.py::lifespan()` → `ethan/memory/session_recovery.py::recover_sessions_on_startup()` → 每个独立 SessionStore 的 `recover_interrupted_runs()`；`ethan/memory/session.py` 仅组合 mixin 与连接接口。
- 下一次真实 lifespan 仍会重新扫描，不用进程全局永久标记掩盖真正重启。CLI、维护、独立读连接不触发启动恢复。对本次遗留运行记录进行持久恢复评估，符合条件才入队自动续接；用户停止、未知副作用及不支持来源保持保守，见 [持久续跑](durable-run-recovery.md)。
- 显式恢复调用者负责确保旧进程已退出、尚无新 producer；它不是运行期清理 API。现有 serve 单实例保护不变，强制双实例仍不安全。

## 服务重启与网络退避的区别

网络退避在当前进程中执行，只处理支持重试的连接/上游故障；不能在服务进程被停止后继续运行。启动恢复保留检查点与部分输出，并将可安全续接的目标写入持久队列，由独立恢复器在服务可用后请求续跑；不会自动重放可能已经发消息、改文件或合并代码的未知工具调用。

服务内 Agent 的 shell 对常见自重启/停止命令（`ethan server restart/stop/uninstall`、`ethan update`、针对 `com.ethan.agent` 的 launchctl 停止操作）直接报错，避免杀掉承载自身与其他会话的进程。该检查是常用命令保护，不是 shell 沙箱；不能保证识别任意脚本或直接 PID kill。部署应由独立终端在在途工作结束后执行，不应使用延迟 shell 绕过。

外部 `ethan server restart` 与 update 共用重启前检查：服务仍活着时，只读默认/命名用户的当前与 legacy sessions.db（只读连接 timeout 5s，短暂锁最多重试 2 次），存在 running 消息或后台任务就拒绝停止服务；探测失败也拒绝。已死服务跳过旧 running 记录，允许恢复。`--force` 是独立 CLI 的显式强制选项，可能中断任务，服务内 shell 仍不得绕过自重启保护。这是检查时刻的快照，不是 drain；检查后新任务进入的竞态仍存在，任意直接 kill/launchctl 也不受外部 CLI 守卫约束。

启动恢复为没有已有 error 的 running 消息补充「服务进程重新启动」说明；保留已有错误、正文和检查点。历史中断记录不会自动修改，不把服务重启伪称为网络重试耗尽。

## 验证

`tests/test_session_startup_recovery.py` 使用真实 SQLite，覆盖维护双连接保持 running、显式恢复两类记录、终态/部分结果保留、重复 init/恢复、单例断线重连、默认/命名用户隔离与第二次真实启动、事务失败回滚/重试。
已有 `tests/test_background_task_persistence.py` 的启动测试改为关闭旧连接后显式恢复。

## English summary

Opening or reconnecting a database is not a process restart. Plain `init()` remains callable without arguments and never changes running records. API lifespan explicitly recovers each configured user's stale running messages and background tasks before starting producers. Both updates commit atomically; failures roll back and prevent silent partial startup. Partial results and terminal states are retained. A later real startup still recovers new stale runs; CLI/maintenance reads and singleton reconnects do not. Eligible interrupted runs are assessed for a durable queue and independent recovery worker; this does not authorize replay of uncertain side effects or stopped work. See [durable recovery](durable-run-recovery.md) for scope and deployment requirements.
