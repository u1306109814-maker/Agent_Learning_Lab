# PostgreSQL 连接与事务实验

本目录用七个脚本逐步验证 PostgreSQL 连接、事务和 Agent 数据库并发约束。第 5.5.3-1 至 5.5.3-3 步对应连接和查询。

## 环境恢复和容器启动

本轮使用 Windows、WSL 2 的 `docker-desktop`、Docker 客户端和服务端 29.10.1，以及 `postgres:17` 容器中的 PostgreSQL 17.12。按[工程说明](../README.md)创建工作区 `.venv`，通过 `python -m pip install -r requirements-dev.txt` 恢复 pytest 9.2.0 和 `psycopg[binary]==3.3.10`，随后运行 `python -m pip check`。当前基础 Python 3.12.14 来自 Codex 运行时缓存。其他电脑使用自己的 Python 3.12 或 3.13 重建虚拟环境。

启动 Docker Desktop 后，在 PowerShell 检查 WSL 版本、现有容器及本机端口。容器已存在且处于停止状态时运行 `docker start agent-postgres`。

```powershell
wsl --list --verbose
docker ps -a --filter "name=agent-postgres"
docker port agent-postgres 5432/tcp
```

连接配置为 `127.0.0.1:5432`、数据库 `agent_lab`、用户 `agent_user`。恢复到新电脑时先准备独立的 PostgreSQL 17 实验实例，循环地址端口映射及数据库、用户须与此配置一致。使用脚本或集成测试前，确认实验用户可登录且有 `public` 模式建表权限。无现有容器时，可按 [PostgreSQL 官方容器镜像说明](https://hub.docker.com/_/postgres)初始化单独的数据卷和实验库。

在工程根目录的交互式 PowerShell 中运行连接验证。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\connection_demo.py
```

程序优先读取进程环境变量 `PGPASSWORD`，缺失时使用 `getpass` 隐藏输入。终端无法隐藏输入时终止并提示配置环境变量。请勿把密码写入代码或工作区设置。

2026-12-14 用 Python 3.12.14 和 Psycopg 3.3.10（binary）实测，查询返回 agent_lab、agent_user、PostgreSQL 17.12。连接上下文负责提交或回滚并关闭连接，异常向调用方传播。

## 第 5.5.3-4 步 · 参数绑定、CRUD 和事务

在工程根目录运行，密码读取方式同上。需要在 agent_lab 的 public 模式下有建表权限。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\crud_demo.py
```

[crud_demo.py](crud_demo.py) 每次创建一张名为 `public.crud_demo_<UUID>` 的普通表，便于新连接读取。建表单独提交，最后用 `finally` 仅删除本次创建的表。强制终止进程可能跳过清理，表名见运行输出。

### 跟着代码看一次事务

1. 用 `conn.cursor()` 创建游标。表名由 `sql.Identifier` 引用，数据值使用不加引号的 `%s`，由 `cur.execute(语句, 参数元组)` 绑定。单个参数写成 `(2,)`。
2. 插入三条任务，用 `fetchone()` 读回任务 2，核对 `O'Reilly 100% ; -- 中文` 原样保存。更新任务 1，删除任务 3，每次立即检查 `rowcount` 为 1。
3. 调用 `commit()`，换新连接用 `fetchall()` 按 ID 读取全部记录，确认只有任务 1 和 2，任务 1 为 `running`、预算 7。
4. 在另一笔事务中把任务 1 改成 `failed`、预算 0，先读回确认。重复插入 ID 1 触发 `UniqueViolation`（23505）。捕获异常后继续查询，收到 `InFailedSqlTransaction`（25P02）。
5. 调用 `rollback()`，原连接恢复查询。新连接再次核对所有记录与第 3 步一致，说明冲突前成功的更新也已撤销。脚本只捕获预期的两类异常，其他错误向外传播。

### 与 sqlite3 对照

本工程 SQLite 用 `?` 绑定参数。用内存库和默认冲突处理实测，捕获重复主键异常后，事务仍可查询先前写入的行。PostgreSQL 本例在回滚前拒绝查询。两者都支持显式提交和回滚。Psycopg 3 的连接退出 `with` 时还会关闭，sqlite3 的连接需要另行关闭。

## PostgreSQL 集成测试

第 5.5.3-5 步复用现有连接和 CRUD 演示。需要 PostgreSQL 17 运行在 `127.0.0.1:5432`，并能以 `agent_user` 登录 `agent_lab`，在 `public` 模式下建表。在工程根目录运行以下 PowerShell 命令。密码由 PowerShell 隐藏输入，pytest 从子进程环境读取。已有安全渠道注入 `PGPASSWORD` 时，可直接设置开关并运行 pytest。

```powershell
$agentLabCredential = [pscredential]::new('agent_user', (Read-Host 'PostgreSQL 密码' -AsSecureString))
$env:PGPASSWORD = $agentLabCredential.GetNetworkCredential().Password
$env:AGENT_LAB_PG_TEST = '1'
try {
    .\.venv\Scripts\python.exe -m pytest .\02_postgresql\tests -q -ra -p no:cacheprovider
} finally {
    Remove-Item Env:PGPASSWORD, Env:AGENT_LAB_PG_TEST
}
```

未设置 `AGENT_LAB_PG_TEST=1` 时，套件报告跳过。显式启用后，缺少密码会产生配置错误，连接或身份认证错误会使测试失败。SQLite 离线测试命令见[工程说明](../README.md#重现-sqlite-验收)。

第 5.5.3-5 步的 3 项测试覆盖真实登录、特殊字符及提交和回滚，以及注入异常后的表清理。CRUD 测试的 fixture 给每次演示分配 UUID，用新连接只读核对对应表是否仍存在，发现残留时报告错误。演示程序负责清理本次成功创建的表。

2026-12-14 实测 PostgreSQL 17.12 集成测试 3 项通过，SQLite 离线回归 76 项通过。另行验证了未启用时 3 项跳过，以及启用后缺少密码和使用错误密码时 pytest 返回非零退出码。

## 第 5.5.5-5.1 步 · MVCC 与行级锁

在工程根目录运行。脚本读取进程环境变量 `PGPASSWORD`，缺失时提示隐藏输入。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\row_lock_demo.py
```

每次运行使用一张 UUID 命名的普通表，初始化两条 `running` 任务，T001 预算 5、T002 预算 8。所有实验事务显式使用 Read Committed。

1. A 扣减 T001 至 4 并保持事务打开。普通 SELECT 在 A 提交前完成，读到已提交的预算 5。
2. A 仍持锁时，另一连接将 T002 扣减至 7 并提交，随后新连接已能读到 7。
3. 工作线程通过队列发布自己的后端 PID，然后向 T001 发起原子扣减。观察连接轮询 `pg_blocking_pids()`，确认事务 A 的 PID 出现在阻塞列表后，A 才提交。等待事务在 A 提交的版本上继续扣减，提交后新连接读到 T001 为 3、T002 为 7。参见 [PostgreSQL 17 的 Read Committed 说明](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED)。

实验事务的锁等待和单条 SQL 超时分别为 10 秒和 15 秒。线程 PID 等待 7 秒，阻塞观察窗口 4 秒，事务 A 提交后等待线程结果 16 秒。数据库健康时，异常退出会先释放 A 的锁，再回收线程和清理实验表。服务器失联或进程被强制终止时，无法保证完成清理。

按上方集成测试命令运行整个套件。新增 2 项测试分别核对实际事务结果、阻塞 PID 及正常清理，并在确认锁等待后注入异常来验证清理。PostgreSQL 17.12 实测 5 项通过，0 项跳过，SQLite 离线回归 76 项通过。未启用集成测试时 5 项明确跳过。

## 第 5.5.5-5.2 步 · SELECT FOR UPDATE 与 SKIP LOCKED

在工程根目录运行，沿用 `PGPASSWORD` 或隐藏密码输入。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\pessimistic_lock_demo.py
```

两个场景各用一张 UUID 命名的普通表，共用 Read Committed 事务、超时设置及清理逻辑。

1. A 执行 `SELECT ... FOR UPDATE` 锁住 T001，预算仍为 5。A 提交前，普通 SELECT 读到 5，另一连接将 T002 扣到 7 并提交。工作线程更新 T001 时，观察连接通过 `pg_blocking_pids()` 确认它被 A 阻塞。A 提交后，等待事务完成扣减并提交，新连接读到 T001 为 4、T002 为 7。
2. 四条任务以 `pending` 初始化。A 按任务 ID 锁住 T001，保持事务打开。B 使用 `ORDER BY task_id LIMIT 1 FOR UPDATE SKIP LOCKED` 选中 T002，在 B 的事务内更新为 `running` 并提交。此时第三个连接读到 T001 仍是 `pending`、T002 已是 `running`。A 随后在自己的事务内更新 T001 并提交。最终 T001、T002 为 `running`，T003、T004 为 `pending`。

`SELECT FOR UPDATE` 锁定记录。正式领取还需要在同一事务内将选中任务更新为 `running` 并成功提交。排序决定当前可锁定任务的选择顺序。被跳过的任务仍可留待后续领取，表级锁也仍可能造成等待。参见 [PostgreSQL 17 SELECT 锁定子句](https://www.postgresql.org/docs/17/sql-select.html#SQL-FOR-UPDATE-SHARE)。

2026-12-14 实测 PostgreSQL 17.12 集成测试 7 项通过，0 项跳过，原有 SQLite 离线回归 76 项通过。命令行创建的两张表均通过 `to_regclass` 确认已经删除。测试沿用上方的集成测试开关和命令。

## 第 5.5.5-5.3 步 · 事务隔离级别

在工程根目录运行，沿用 `PGPASSWORD` 或隐藏密码输入。每个场景创建并清理自己的 UUID 普通表。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\isolation_demo.py
```

快照实验的每次查询同时读取 T001 预算和 running 任务数。A 第一次查询后，独立连接 B 将预算从 5 扣到 4、插入第三条任务并提交。PostgreSQL 17.12 实测如下。

| A 的隔离级别 | A 第一次查询 | B 提交后 A 第二次查询 | A 结束后新连接 |
| --- | --- | --- | --- |
| Read Committed | (5, 2) | (4, 3) | (4, 3) |
| Repeatable Read | (5, 2) | (5, 2) | (4, 3) |

Read Committed 第二次查询看到预算变化和新增的匹配行，分别对应不可重复读和幻读。PostgreSQL 的 Repeatable Read 在上述读取中持续使用同一事务快照。参见 [PostgreSQL 17 事务隔离说明](https://www.postgresql.org/docs/17/transaction-iso.html)。

并发实验中，两个事务各自按用户 U001 查询 running 任务数。确认都是 2 后，经 Barrier 放行，各自插入不同的任务 ID。Repeatable Read 下两笔都提交，最终有 4 条。Serializable 下本次 T003 在提交时收到真实 `SerializationFailure`（`40001`），T004 提交成功。新连接只读到 T001、T002、T004，验证失败事务没有留下插入的记录。

Serializable 的失败方和报错阶段随调度变化。应用在同一事务内执行计数检查和插入，数据库通过拒绝不可序列化的执行顺序保护本例的约束。本步只记录失败并核对回滚结果。锁等待和单条 SQL 超时沿用 10 秒和 15 秒，Barrier 等待 8 秒，每次取线程结果最多等待 30 秒。

新增 4 个参数化测试用例。真实 PostgreSQL 集成测试 11 项通过、0 项跳过，SQLite 离线回归 76 项通过。用新连接确认命令行演示的四张表均已删除。

## 第 5.5.5-5.4 步 · 死锁、锁等待超时与事务重试

在工程根目录运行。密码沿用进程环境变量 `PGPASSWORD` 或隐藏输入。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\transaction_retry_demo.py
```

### PostgreSQL 17.12 实测

预算场景初始为 T001=5、T002=8。两笔预算事务都计划为每条任务扣减 1。

| 场景 | 尝试次数 | 数据库结果 |
| --- | --- | --- |
| 相反顺序制造死锁 | 1、1 | 一笔提交，另一笔收到 `40P01` 并整笔回滚，最终预算 4、7 |
| 统一按 T001、T002 加锁 | 1、1 | 两笔提交，最终预算 3、6 |
| 锁等待超时 | B 仅 1 次 | B 先扣 T002，再等待 T001 超时并收到 `55P03`。新连接读到回滚后预算 5、8，A 释放锁后独立扣减 T001，最终 4、8 |
| 死锁后重试 | 1、2 | 失败方收到 `40P01`，用新事务成功重试，最终预算 3、6 |
| 序列化失败后重试 | 2、1 | T003 收到 `40001`，重读任务数为 3 后拒绝创建。T004 提交成功，最终保留 T001、T002、T004 |

相反顺序的首次尝试在拿到第一把锁后用 Barrier 会合。统一顺序在取锁前会合。实测服务器死锁检测阈值为 1 秒，低于实验事务的 10 秒锁等待上限。锁等待超时场景单独给 B 设置 `SET LOCAL lock_timeout = '250ms'`。五张命令行实验表均已由新连接确认删除。

### 重试边界和测试

重试包住完整事务，包含 COMMIT。只捕获 `40P01` 和 `40001`，退出事务上下文并释放连接后才退避。默认最多 3 次尝试，默认时间预算 10 秒，退避从 0 到 `50ms × 2^(尝试次数 - 1)` 均匀取值。时间预算约束后续尝试的启动，已经启动的 SQL 由事务内 SQL 和锁等待超时约束。重试执行数据库事务逻辑，外部调用在其作用域之外。参见 [PostgreSQL 17 序列化失败处理](https://www.postgresql.org/docs/17/mvcc-serialization-failure-handling.html)。

按上方集成测试命令运行，有效凭据下 16 项真实集成测试、5 项离线重试单元测试全部通过，0 项跳过。关闭 `AGENT_LAB_PG_TEST` 后，5 项离线策略测试依然执行，16 项数据库测试明确跳过。单元测试覆盖提交阶段失败、尝试次数耗尽、退避窗口、预算耗尽及其他异常传播。SQLite 离线回归 76 项通过。

## 第 5.5.6 节 · 多进程预算及审批并发验证

在工程根目录运行，沿用进程环境变量 `PGPASSWORD` 或隐藏输入。集成测试命令沿用上方说明。

```powershell
.\.venv\Scripts\python.exe .\02_postgresql\business_concurrency_demo.py
```

每组创建三张 UUID 命名的普通表，包含诊断任务、工具调用及审批记录。三个表使用 `TIMESTAMPTZ` 记录创建时间。预算有非负检查，状态有取值检查，工具和审批记录外键指向任务。工具记录使用 `UNIQUE(task_id, tool_call_id)`。

每个 `spawn` 子进程用自己的 Read Committed 连接。Barrier 对齐首次写入，进程等待共用 50 秒截止时间，锁等待和单条 SQL 的超时分别为 10 秒和 15 秒。联合事务按审批、任务、工具记录顺序写入。预算用条件 `UPDATE ... RETURNING` 决定是否能扣减，读取剩余预算仅用于核对状态和区分拒绝原因。审批的条件更新同时检查审批 ID、任务归属和 `approved` 状态，提交成功后才报告领取成功。Read Committed 下，并发更新等待结束后会重新检查更新条件。参见 [PostgreSQL 17 事务隔离说明](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED)。

预算不足触发事务回滚。如果本组工具调用唯一约束返回 `23505`，在整笔事务回滚后将其归类为重复调用。预算已无法扣减时也会检查是否已有同一调用。其他数据库异常仍会传播，只有 `40P01` 与 `40001` 适用已有的完整事务重试。重试时跳过首次进程屏障。

### PostgreSQL 17.12 实测

| 场景 | 提交及回滚结果 |
| --- | --- |
| 10 进程竞争 3 单位预算 | 3 次成功，7 次预算不足，最终预算 0，3 条预留 |
| 10 进程提交同一调用 | 1 次成功，9 次 `23505`，最终预算 2，1 条预留 |
| 4 进程领取同一审批 | 1 次成功，3 次未领取，审批最终为 `executing` |
| 联合事务成功 | 审批转为 `executing`，预算从 3 到 2，新增 1 条预留 |
| 联合事务预算不足 | 回滚后仍为 `approved`，预算 0，0 条预留 |
| 联合事务工具记录冲突 | 收到 `23505`，审批恢复为 `approved`，预算仍为 2，仅保留预置记录 |
| 不同任务独立更新 | `pg_blocking_pids(1211)` 返回 `[1210]`。T001 仍被阻塞时，新连接读到 T002 已提交，预算为 T001=3、T002=2。释放 T001 的锁后两个任务预算均为 2，各有 1 条预留 |

新连接确认命令行运行创建的 21 张实验表已全部删除。全量测试为 23 项真实集成、5 项离线重试策略、76 项 SQLite 离线回归，累计 104 项通过。本实验验证数据库层面的预算预留及审批执行准入。外部工具的 exactly-once 执行需要单独设计和验证。

## 第 5.5.8-1 步 · 综合验收

依次在工程根目录用 `.\.venv\Scripts\python.exe` 运行下表的七个脚本。公共事务、超时及实验表管理在 `row_lock_demo.py`，真实集成测试与离线重试策略测试位于 `tests/`，密码和启用条件由 `tests/conftest.py` 处理。

| 脚本路径 | 核心知识点及本轮观察 | 耗时 |
| --- | --- | ---: |
| `02_postgresql/connection_demo.py` | Windows TCP 连接 `agent_lab`、`agent_user`，服务器 17.12，连接退出后释放 | 1.20 秒 |
| `02_postgresql/crud_demo.py` | 特殊字符参数往返，更新和删除各影响 1 行，`23505` 后查询收到 `25P02`，回滚恢复预算 7 | 1.23 秒 |
| `02_postgresql/row_lock_demo.py` | MVCC 旧版本读取 5，同一行发生真实阻塞，不同行先提交，最终预算 3、7 | 1.39 秒 |
| `02_postgresql/pessimistic_lock_demo.py` | `FOR UPDATE` 提前持锁，最终预算 4、7；`SKIP LOCKED` 分别领取 T001、T002 | 1.45 秒 |
| `02_postgresql/isolation_demo.py` | 读已提交更新为 (4, 3)，可重复读仍见 (5, 2)；可重复读双写后 4 条，Serializable 提交遇 `40001` 后 3 条 | 1.70 秒 |
| `02_postgresql/transaction_retry_demo.py` | `40P01` 和 `55P03` 复现；统一锁顺序双提交；死锁重试无重复扣减，`40001` 后重读并拒绝超限插入 | 4.00 秒 |
| `02_postgresql/business_concurrency_demo.py` | 预算 3 成功 7 拒绝，重复调用 1 成功 9 次 `23505`，审批 1 成功 3 未领取；联合事务两条回滚路径和不同行并发通过 | 9.61 秒 |

使用新连接按本轮名称逐一核对 34 张命令行实验表均不存在。每个脚本后及测试后比对 `agent_lab` 的非系统关系清单，前后均为零。核对范围为本实验库。

| 测试套件 | 通过 | 失败 | 错误 | 跳过 | pytest 耗时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| SQLite 离线 | 76 | 0 | 0 | 0 | 3.75 秒 |
| PostgreSQL 真实集成 | 23 | 0 | 0 | 0 | 15.55 秒 |
| 离线重试策略 | 5 | 0 | 0 | 0 | 0.67 秒 |
| 合计 | 104 | 0 | 0 | 0 | 19.97 秒 |

集成与策略测试按测试名拆分计时。5 个策略用例分别属于 `test_commit_failure_exhausts_attempts_and_backs_off`、`test_retry_time_budget` 和 `test_other_errors_are_not_retried`，其余 23 项使用真实数据库。离线策略运行时移除 `AGENT_LAB_PG_TEST` 和 `PGPASSWORD`。单独运行身份测试时，启用开关但缺少密码得到 1 个准备阶段错误，使用错误密码得到 1 个认证失败，均未跳过。这两项检查独立于 104 项正常回归。

### 能力边界与下一阶段

- 当前是独立学习实验，生产级 Agent 数据库服务还需要身份授权、迁移、运维和故障恢复设计。数据库角色与权限仅完成理论学习，本轮未做实际权限改造。
- 数据库审批与预算准入的成功只确认数据库状态。外部工具的 exactly-once 执行仍需另外设计与验证。
- 事务重试时间预算限制后续尝试的开始时间。已开始的尝试仍受各自数据库和连接超时约束，整体结束时间可能超过该预算。
- 强制终止进程或数据库失联可能留下实验对象。清理前应核对本轮创建的 UUID 表名，只处理可归属本轮的对象。
- 后续 SQLAlchemy 学习可在独立实验目录里对照 Psycopg 的连接与事务边界，复用提交、回滚、预算和审批测试预期。批准进入下一阶段后再引入新依赖。
