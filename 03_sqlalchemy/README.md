# SQLAlchemy 同步与异步实验

## 第 5.6.9-1 步 · 综合审查与回归

2026-12-15 综合回归共 **153 项通过，0 失败，0 跳过**。其中 SQLite 76 项，PostgreSQL 28 项，SQLAlchemy 49 项。SQLAlchemy 套件包括 7 项真实 Alembic 测试和 1 项离线故障注入。全工程真实集成 71 项、离线 82 项。运行命令见 [根目录全量回归](../README.md#全量回归)。

| 审查范围 | 验收结论 |
| --- | --- |
| ORM 与迁移 | 四表的字段、关系及数据库约束与初始迁移对应。升级、回退及再次升级仅触及绑定的 UUID Schema。 |
| Engine、Session 与并发 | 共享的是 Engine 及 Session 工厂，每个并发任务建立独立 Session。事务作用域归还连接，Engine 释放原池。 |
| Repository 与 Service | Repository 接收 Session 参数。Service 依次领取审批、扣减预算、预留调用，在提交后交付结果。唯一冲突按 SQLSTATE 和约束名识别。 |
| 超时、取消与恢复 | 集成测试检查回滚、连接归还和取消传播。模拟提交响应丢失使用独立 Session 核对记录，模拟工具写入保持原执行次数。 |

修复了异步演示抛出异常时跳过清理**验证**的问题。现在异常路径也检查原连接池并独立验证 Schema 已移除。已有事务测试加入故障注入，确认原始异常传播、池归零、Schema 删除。

依赖版本见 [requirements-dev.txt](../requirements-dev.txt)，`pip check` 已通过。带真实 PostgreSQL 的回归沿用 `AGENT_LAB_PG_TEST=1`、`PGPASSWORD` 和 Windows Selector 循环。迁移使用同步 Engine，能力限于实验 Schema 的单线迁移。工具执行及故障恢复使用模拟副作用，尚未验证真实 MCP 或网络中断。

## 第 5.6.8-3 步 · Alembic 迁移实验

实测使用 Alembic 1.20.1、SQLAlchemy 2.0.59、Psycopg 3.3.10 和 PostgreSQL 17.12。工程根目录的开发依赖已固定版本。运行前沿用现有 PostgreSQL 配置及 `PGPASSWORD`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe .\03_sqlalchemy\migration_demo.py
$env:AGENT_LAB_PG_TEST = "1"
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests\test_migration.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

[初始迁移 0001](migration_lab/versions/0001_initial.py)固定声明四张业务表、外键、唯一约束、CHECK、JSONB 和诊断任务索引。[迁移 0002](migration_lab/versions/0002_add_task_version.py)只为任务表新增 `version INTEGER NOT NULL DEFAULT 1`，回退时删除该列。两条 revision 构成 `base → 0001 → 0002`。

实际生成命令为 `python .\03_sqlalchemy\migration_demo.py --generate-version`，内部调用 `command.revision(..., autogenerate=True)`，等价于 `revision --autogenerate`。操作白名单要求只增加和删除 `diagnosis_tasks.version`。生成的脚本只有这两项变更，审查后将两处 UUID Schema 字面量改为 `op.get_context().version_table_schema` 并调整了排版。仓库已有 0002，演示入口会拒绝再次生成，专项测试改用临时目录生成并执行。

同步 Engine 每次绑定独立 UUID Schema。DDL、外键及 `alembic_version` 显式指定 Schema。反射仅比较该 Schema 中的四张目标表，事务内的 `search_path` 限定为 `pg_catalog`。未绑定本次连接和 Schema 时拒绝执行。清理只删本轮的已知表及 Schema，最后用独立连接核验删除结果。

| 验证项 | 真实 PostgreSQL 实测 |
| --- | --- |
| `current`、`history`、`heads` | 初始版本 0001，最新版本 0002，单线迁移链。 |
| `upgrade head` | 两条旧任务均为 version 1，未指定 version 的新任务也获得 1。四张表原有字段值、关联和记录数全部一致。 |
| `downgrade -1` | 删除 version 列、回退至 0001，保留全部业务记录，含新增任务。 |
| 再次及重复 `upgrade head` | 恢复至 0002。回退前曾设为 5 的任务重新初始化为 1，重复升级保留现有值。 |
| `check` | 未检测到需要新增的升级操作。专项另用真实写入检查 NOT NULL、外键、联合唯一及预算 CHECK，并反射索引。 |

`stamp` 只调整数据库的版本标记，跳过 DDL。误用可能让版本号与实际结构不一致。回退只执行脚本定义的反向变更，被删除列中的历史值需依赖备份等方式恢复。`check` 的能力受自动比较范围限制，业务数据和部分约束仍需独立验证。

新增 7 项真实集成测试，原有 146 项回归全部通过。累计 **153 项通过，0 失败，0 跳过**，其中真实集成 71 项、离线 82 项。最终演示及专项创建的 9 个实验 Schema 均已清理，数据库对象与连接清单在全量验证前后保持一致，`pip check` 通过。

## 第 5.6.7-3 步 · Repository 工程实践

四个 Repository 按方法接收调用方传入的 AsyncSession。用户、任务、审批及工具记录查询可以返回 ORM 对象供 Service 内部使用。DiagnosisService 在 Session 关闭前提取普通字典，任务不存在时返回 `None`。参见 [repositories.py](repositories.py) 和 [services.py](services.py)。

ToolExecutionService 为每次调用建立独立事务，在同一 Session 内依次领取审批、原子扣减预算、创建工具预留并 flush。退出事务上下文后才返回 `record_id` 和 `remaining_budget`。保存成功结果使用独立短事务，找不到原工具记录时返回 `None`。上一步的异步并发演示复用这些数据库操作。

`ApprovalUnavailable` 和 `NoBudget` 会让事务回滚。只有 INSERT 阶段收到 SQLSTATE `23505` 且约束名为 `uq_tool_calls_task_call` 时才转为 `DuplicateToolCall`。提交异常原样传播，调用方仍需区分提交结果未知的情况。

在工程根目录沿用本机 `PGPASSWORD` 后运行。

```powershell
$env:AGENT_LAB_PG_TEST = "1"
.\.venv\Scripts\python.exe .\03_sqlalchemy\repository_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests\test_repository.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

| 验证项 | PostgreSQL 17.12 实测结果 |
| --- | --- |
| 查询和普通数据 | 四个 Repository 均可读取种子数据，任务字典在 Session 关闭后可读取和 JSON 序列化。缺失任务返回 `None`。 |
| 联合事务与结果保存 | 审批进入 executing，预算 5 → 4，新增 1 条 reserved。另开事务保存 `{"value": 7}` 后记录变为 success，预算仍为 4。 |
| 失败回滚 | 审批与任务不匹配、预算为 0、工具调用编号重复三组均恢复到各自的初始状态。相同 SQLSTATE 23505 的主键冲突保留原始 IntegrityError。 |
| 共享 Service 并发 | Barrier 放行 4 个持有独立 Session 和数据库连接的协程。2 个成功、2 个预算不足，预算 2 → 0，新建 2 条 reserved。仅成功者的审批进入 executing。 |
| 事务边界 | 同一调用的 Repository 共用一个 Session。调用方执行 flush 后，独立 Session 看不到未提交记录。调用方关闭 Session 后该记录已回滚。 |

演示 6 个场景和新增 7 项真实集成测试共使用 13 个独立 UUID Schema，均已清理。实验结束时无遗留异步任务，释放前后借出数和释放后原池空闲数均为 0。原有 139 项全部通过，累计 **146 通过，0 失败，0 跳过**，其中真实集成 64 项、离线 82 项。

结果保存用现有模型记录成功状态，调用方负责确认业务结果。该实验的范围限于数据库预留和结果持久化。真实工具执行、工具状态机、请求鉴权与提交结果未知后的恢复流程属于独立问题。

## 第 5.6.6-4 步 · 异步并发安全

[演示程序](async_concurrency_demo.py)和[专项测试](tests/test_async_concurrency.py)复用上一步的 ORM、连接配置及 `run_experiment`。2026-12-14 在 Windows、Python 3.13.12、SQLAlchemy 2.0.59、Psycopg 3.3.10 和 PostgreSQL 17.12 上验证。

在工程根目录用 PowerShell 运行。沿用本机 `PGPASSWORD`，真实测试需启用集成开关。仅验证离线模拟写入时，在专项命令末尾追加 `-k offline`，无需数据库密码。

```powershell
$env:AGENT_LAB_PG_TEST = "1"
.\.venv\Scripts\python.exe .\03_sqlalchemy\async_concurrency_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests\test_async_concurrency.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

| 实验与入口 | 同步方式和实测结果 |
| --- | --- |
| 1 · `isolation` | Barrier 放行 10 个协程，每个使用自己的 Session。Event 等到 3 个不同 PostgreSQL 后端同时在事务内，峰值为 3。结束后重新取得全部 3 个许可。 |
| 2 · `budget` | 条件 UPDATE 只扣 running 且预算大于 0 的任务。10 个请求有 3 个提交，RETURNING 分别得到 2、1、0，另 7 个预算不足。最终预算 0，预留 3 条。获胜顺序可变。 |
| 3 · `duplicates`、`approvals` | 10 个相同请求仅 1 个提交，9 个命中 23505 和 uq_tool_calls_task_call，预算 10 → 9。错误任务不能领取审批，4 个合法请求仅 1 个将 approved 改为 executing。 |
| 4 · `joint` | 按审批、任务、工具记录的固定顺序写入。成功组预算 5 → 4，新增 1 条。零预算组恢复 approved。冲突组预算从 4 扣至 3 后恢复 4，保留原记录，审批恢复 approved。 |
| 5 · `statement_timeout`、`lock_timeout` | SET LOCAL 限时 150 ms。长查询触发 57014，预算恢复 5。持锁协程确认加锁后才让另一事务更新，触发 55P03，审批回滚，后续独立事务可扣至 4。 |
| 6 · `user_cancel`、`client_timeout` | UPDATE 返回 4 后主动取消，工作协程向调用方传播 CancelledError，许可可重取。另一组在长查询期间触发 250 ms 客户端期限，外层收到 TimeoutError。两组预算均恢复 5。 |
| 7 · `commit_recovery`、`tool_recovery` | 提交前失败留下预算 5、记录 0。真实提交后模拟响应丢失，反复核对仍为预算 4、记录 1。两个模拟写请求各产生一次副作用，响应未知时不退款，保存失败只重试保存。 |

### 如何判断结果

- `factory.begin()` 统一提交或回滚，辅助函数不提交。只有退出事务后才返回预留成功。`remaining is None` 表示没有匹配行。本实验预先确认 T001 存在且运行中，因此可判为预算不足。
- 使用新 Session 按原任务、工具调用编号和参数核对。单次查无记录保持 UNKNOWN，参数不符返回 MISMATCH，匹配只确认已提交预留。三者都不授权重放工具。响应丢失在应用层注入，未断开数据库网络。UNKNOWN 仅用于实验决策，工具记录仍为 reserved，未实现持久化恢复或外部写入恰好一次保证。
- 每个场景在独立 UUID Schema 中运行。同步准备和清理位于事件循环外，异步 Engine 在同一 Selector 循环内创建和释放。TaskGroup 等待子任务退出，异步场景设 25 秒保护期限，取消后的清理可能额外耗时。
- 超时及取消后的探测值 `(0, 1, 0, 5)` 依次为借出连接数、SELECT 1 结果、本轮锁等待数和重新锁定后读取的预算。连接池输出 `(0, 0, 0)` 依次为释放前借出数、释放后借出数和空闲数。

本轮 11 个演示场景和 11 项真实专项测试共清理 22 个 UUID Schema，无遗留协程或借出连接。另有 1 项离线故障注入测试。原有 127 项回归通过，累计 **139 项通过，0 失败，0 跳过**，其中真实集成 57 项、离线 82 项。

## 第 5.6.5-4 步 · 异步数据库访问

[异步演示](async_session_demo.py)和[六项测试](tests/test_async_session.py)使用现有 PostgreSQL 17.12。2026-12-14 实测环境为 Windows、Python 3.13.12、SQLAlchemy 2.0.59、Psycopg 3.3.10。未新增依赖。

### 本步复现

在工程根目录执行。CLI 复用已有密码读取逻辑。测试需要在当前进程中安全提供 `PGPASSWORD` 并启用集成开关。不要将密码写入命令或仓库。未启用开关时跳过集成测试，启用但缺少密码时报告配置错误。

```powershell
.\.venv\Scripts\python.exe .\03_sqlalchemy\async_session_demo.py
$env:AGENT_LAB_PG_TEST = '1'
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests\test_async_session.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
foreach ($suite in '01_database_sql','02_postgresql','03_sqlalchemy') {
    .\.venv\Scripts\python.exe -m pytest ".\$suite\tests" --ignore=03_sqlalchemy/tests/test_async_session.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
    if ($LASTEXITCODE -ne 0) { throw "回归失败 $suite" }
}
```

专项 6 项（1.57 秒），原 SQLite 76 项（2.32 秒）、PostgreSQL 及离线策略 28 项（6.69 秒）、原 SQLAlchemy 17 项（4.20 秒）。分组执行累计 **127 项通过，0 失败，0 跳过**。下文此前章节的测试数为各阶段的历史读数。

### 本步连接与事务边界

1. 同步入口 `run_experiment` 通过 `orm_model_demo.experiment_schema` 创建独立 UUID Schema，复用已有四表及配置。只传入 URL 对象和 Schema 名，不向事件循环传入同步连接。
2. 每组调用一次 `asyncio.run`。Windows 在本次运行中使用 Selector 事件循环，兼容 Psycopg 异步连接。循环内用 `create_async_engine` 和 `postgresql+psycopg` 创建独立连接池，显式使用 READ COMMITTED 和相同的 Schema 映射。每组初始化 T001、预算 5、一条 read 工具记录和审批记录。
3. `async_sessionmaker(engine, expire_on_commit=False)` 统一创建 Session。普通上下文负责关闭 Session，未提交修改随之回滚。`factory.begin()` 正常退出提交，异常退出回滚。联合事务的辅助函数只执行条件 UPDATE 和登记记录，业务异常在上下文外捕获。
4. SQL 监测通过 `engine.sync_engine` 的公开 `after_cursor_execute` 事件记录成功执行的语句类型。每个观察窗口在 finally 中解除监听并用 `event.contains` 核验。失败的隐式 I/O 用异常类型验证。
5. 在同一循环内通过 finally 执行 `await engine.dispose()`。循环退出后，同步清理本轮 Schema，再由独立连接确认删除。CLI 和测试分别核验了 6 个 Schema。每组释放前借出数、释放后原池借出数与闲置数均为 0。

### 哪些操作需要 await

| 操作 | 示例 |
| --- | --- |
| 使用 async with | `factory()`、`factory.begin()` |
| 需要 await | `session.get()`、`scalars()`、`scalar()`、`execute()`、`flush()`、`commit()`、`delete()`、`refresh()`、`engine.dispose()` |
| 直接调用或赋值 | 构造 ORM 对象、`session.add()`、修改已加载属性、构造 select、`inspect()` |
| 普通结果接口 | `rows = await session.scalars(stmt)` 后直接使用 `rows.all()`、`one()` 或 `one_or_none()`，本实验使用缓冲结果 |

### 六组实测结果

| 函数 | 观察结果 |
| --- | --- |
| `connections` | SELECT 1 返回 1，数据库为 agent_lab，实际驱动为 psycopg.AsyncConnection。两个独立 Session 先后复用同一驱动连接（本次后端 PID 756），各自关闭后借出数为 0。 |
| `crud` | 新增无子记录的 T002，默认预算 8。按主键和 pending 状态都查到它，改为 completed 后重新读取成功，删除后读取为 None。写入顺序 INSERT → UPDATE → DELETE，T001 仍为 running。 |
| `transactions` | 未提交时事务内读到 4，关闭后恢复 5。自动提交后为 4。条件 UPDATE RETURNING 得到 3 后、登记前注入异常，回滚后为 4，仍只有 read。成功分支 UPDATE → INSERT，提交后为 3，read 和 inspect 均为 reserved。 |
| `implicit_io` | 已绑定对象访问未加载关系、提交后访问过期预算，分别得到 MissingGreenlet。禁用提交过期后读预算 5，追加 0 条 SQL。关闭 Session 后读未加载关系得到 DetachedInstanceError。 |
| `loading` | selectinload 在等待 scalars 期间执行两次 SELECT。另一 Session 显式 refresh 关系也执行两次 SELECT。两种方式都读到 read，随后访问追加 0 条 SQL。独立写事务提交 3 后，显式刷新普通预算字段执行一次 SELECT，读数从 5 变为 3。 |
| `export_detail` | get_task_detail 返回 T001、running、预算 5 和 read/reserved 的普通字典。未知任务返回 None。关闭后借出数为 0，JSON 往返一致，序列化追加 0 条 SQL。 |

禁用提交过期只能保留已加载的值，不能加载未读取的关系，也不保证值始终最新。需要关联数据时提前加载或显式刷新。以上连接复用、查询次数为当前版本和数据规模的观察结果。范围限于顺序访问，未验证共享 Session 的并发操作或取消恢复。

## 第 5.6.4-4 步 · Session、事务与对象生命周期

[实验脚本](session_demo.py)和[七项集成测试](tests/test_session.py)复用 `orm_model_demo.experiment_schema`、原 Engine 工厂和四张 ORM 表。每组在独立 UUID Schema 中初始化 T001（running，预算 5）及一次 read 调用，使用绑定到 READ COMMITTED 的 `sessionmaker`。下方旧章节的解释器版本和测试数仅对应当时的验收环境。

### 复现

本机 2026-12-14 实测 Python 3.13.12、SQLAlchemy 2.0.59、Psycopg 3.3.10（Python 实现配合 libpq）、PostgreSQL 17.12。使用已有 `agent_lab`，不需要改动容器或权限。在工程根目录运行。CLI 未设置 `PGPASSWORD` 时可在终端隐藏输入，测试沿用 `postgres_password` 夹具，需通过可信方式向当前进程提供 `PGPASSWORD`。

```powershell
.\.venv\Scripts\python.exe .\03_sqlalchemy\session_demo.py
$env:AGENT_LAB_PG_TEST = '1'
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests\test_session.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

未开集成开关时测试会跳过。启用后缺少密码会报错。下列回归命令对应当时的同步实验版本。当前版本请使用文首异步实验的回归命令。

```powershell
foreach ($suite in '01_database_sql','02_postgresql','03_sqlalchemy') {
    .\.venv\Scripts\python.exe -m pytest ".\$suite\tests" --ignore=03_sqlalchemy/tests/test_session.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
    if ($LASTEXITCODE -ne 0) { throw "回归失败 $suite" }
}
```

### 七项实验的读数

1. **事务边界**。普通 `with factory()` 中刷新后本事务读到 4，退出未提交，其他 Session 读到 5。手动提交后为 3，`with factory.begin()` 正常退出后为 2。最后将预算改为 1，记录到 UPDATE、SELECT 且确实读到 1 后才注入异常。自动回滚后仍为 2。每条路径退出后对象都已脱离，池中借出连接数为 0。
2. **刷新与可见性**。先回滚再提交，两条分支各自打开 A、B 两个 Session，起点均为 5。属性赋值时没有 SQL，显式 flush 产生一次 UPDATE。随后 A 查标量列为 4，B 普通查询为 5。A 回滚时 B 再查为 5，A 提交时 B 再查为 4。每条分支均记录一次 UPDATE 和三次 SELECT。
3. **自动刷新**。默认 ORM 查询触发 UPDATE → SELECT，当前查询返回 4，独立事务仍读到 5。回滚后另开 Session，在 `no_autoflush` 内先 SELECT 得到 5，commit 仍发出 UPDATE，独立读取为 4。
4. **失败后恢复**。负预算在 ORM 查询触发 autoflush 时违反 `ck_diagnosis_tasks_budget`，得到 `IntegrityError` 和 SQLSTATE `23514`。此时再查询得到 `PendingRollbackError`。原 Session 显式 rollback 后，refresh 发出一次 SELECT，对象、本事务标量查询和独立查询均为 5。
5. **Identity Map**。A 保留强引用，前两次 get 得到同一实例，分别执行 1、0 次 SELECT。B 使用另一个实例提交 3 后，A 属性仍为 5，再次 get 仍是原对象，未发 SQL。refresh 追加一次 SELECT 后为 3。READ COMMITTED 只能影响实际发出的查询。
6. **五种对象状态**。使用无子记录的 T002 单独验证，见下表。对象状态来自 `inspect()`，每行的可见性均由新 Session 查询主键列确认。
7. **提交过期与脱离**。五个场景各用独立 Session，见下表。读取关系之前先检查是否已加载，避免观察动作提前触发 SQL。

| T002 观察点 | 对象状态 | 独立 Session 可见 |
| --- | --- | --- |
| 刚创建 | Transient | 否 |
| add | Pending | 否 |
| 插入 flush | Persistent | 否 |
| 插入 commit | Persistent | 是 |
| close | Detached | 是 |
| 新 Session 重新读取后删除并 flush | Deleted | 是 |
| 删除 rollback | Persistent | 是 |
| 再次删除并 commit | Detached | 否 |

Persistent 表示对象已经在 Session 中具有持久化身份。插入 flush 后仍可回滚，只有提交后其他事务才看得到新增行。

| 场景 | 条件 | 实测 |
| --- | --- | --- |
| A | 过期，Session 仍打开 | 提交后访问预算，追加 1 次 SELECT 得到 5 |
| B | 过期，关闭前未重载 | 访问预算触发 DetachedInstanceError |
| C | 不过期，未加载关系 | 脱离后预算为 5，访问 tool_calls 触发 DetachedInstanceError |
| D | 不过期，selectinload | 预加载共 2 次 SELECT，关闭后可读 read，追加 0 条 SQL |
| E | 在 Session 内建立普通字典 | 关闭后 JSON 往返一致，包含 T001、running、预算 5 和 read/reserved，追加 0 条 SQL |

### 测量边界与清理

`trace_sql` 在当前实验 Engine 的公开 `after_cursor_execute` 事件中只记录成功执行的 SQL 类型，退出即移除。窗口内可能有两个 Session，读数按调用顺序解释。事务控制不计入 SQL 列表，失败语句用真实异常和 SQLSTATE 核验。标量查询直接读字段，Identity Map 实验才专门比较 Python 对象。

CLI 和测试各自创建并独立确认删除 7 个 UUID Schema。退出时检查借出数，原 Engine 释放后检查原池借出和闲置数均为 0。没有按前缀批量清理或级联删除。进程被强制终止或数据库断连时，清理可能中断。

专项 7 项（1.15 秒），原 SQLite 76 项（2.00 秒）、PostgreSQL 及离线策略 28 项（5.82 秒）、原 SQLAlchemy 10 项（3.32 秒）。累计 **121 项通过，0 项跳过**。

## 第 5.6.2-1 步 · 基础连接

第 5.6.2-1 步通过 SQLAlchemy 2.x 连接既有 PostgreSQL 实验库，验证查询和资源释放。

## 环境与依赖

本轮使用项目 `.venv` 中的 Python 3.12.14、SQLAlchemy 2.0.59、Psycopg 3.3.10（binary）和 greenlet 3.5.6。依赖清单固定 `SQLAlchemy[asyncio]==2.0.59`，由 asyncio extra 拉取 greenlet，为后续异步学习准备依赖。本实验使用同步 Engine。

在工程根目录恢复依赖并检查。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
```

## 连接与复现

启动现有的 `agent-postgres` 容器后，从 Windows 访问 `127.0.0.1:5432` 上的 `agent_lab`，用户为 `agent_user`。SQLAlchemy URL 使用 `postgresql+psycopg`，连接参数与已归档的 PostgreSQL 实验一致。程序复用原有 `read_password()`，优先使用进程环境变量 `PGPASSWORD`，否则在支持隐藏输入的终端读取密码。凭据通过 `URL.create()` 的独立参数传递。

```powershell
.\.venv\Scripts\python.exe .\03_sqlalchemy\connection_demo.py
```

2026-12-14 实测 `SELECT 1 = 1`、数据库 `agent_lab`、用户 `agent_user`、PostgreSQL 17.12。退出 `engine.connect()` 上下文时连接归还，`finally` 中的 `engine.dispose()` 随后关闭已归还的物理连接。

## 集成测试

沿用 [PostgreSQL 集成测试配置](../02_postgresql/README.md#postgresql-集成测试)，在执行前设置 `AGENT_LAB_PG_TEST=1` 和进程环境变量 `PGPASSWORD`。已有凭据时运行下方命令。

```powershell
.\.venv\Scripts\python.exe -m pytest .\03_sqlalchemy\tests -q -ra -p no:cacheprovider
```

新增 2 项集成测试均通过，用真实连接验证查询结果、正常释放以及除零 SQL 错误（`22012`）后的释放，耗时 0.66 秒。关闭开关时 2 项跳过。显式启用但缺密码时会报告准备错误，使用错误密码时报告认证失败。原有 PostgreSQL 真实集成 23 项、离线重试策略 5 项和 SQLite 离线 76 项均通过，正常验收累计 106 项通过，0 项跳过。

## 第 5.6.2-4 步 · Engine 与连接池

复用相同的 `postgresql+psycopg` 连接配置和密码路径。从工程根目录运行。

```powershell
.\.venv\Scripts\python.exe .\03_sqlalchemy\pool_demo.py
```

使用公开连接池事件 `connect`、`checkout`、`checkin`、`close`、`invalidate`，并用 `size()`、`checkedout()`、`checkedin()` 和 `overflow()` 核对容量及生命周期。2026-12-14 在 SQLAlchemy 2.0.59、Psycopg 3.3.10 和 PostgreSQL 17.12 上的连接池观测如下。PID 随运行变化。

| 场景 | 实测 |
|---|---|
| 按需建连 | Engine 创建后 0 次物理建连，首次借出后 1 次，`SELECT 1` 返回 1 |
| 连接复用 | 两次借出均为 PID 2322。第一次归还后 1 条空闲连接，全程只建连 1 次，释放 Engine 后物理连接已关闭 |
| 容量限制 | 基础容量 2、溢出上限 1，同时持有 PID 2323、2324、2325。满载时借出 3、空闲 0、溢出 1。全部归还后借出 0、空闲 2、溢出 0，PID 2324 已关闭 |
| 借出超时 | 满载时第四次借出等待约 1.016 秒，抛出真实 `sqlalchemy.exc.TimeoutError`。归还 PID 2323 后可再次借出并成功查询 |
| pre_ping | 独立 Psycopg 会话核对本轮唯一标记、PID、后端启动时间、库名、角色和空闲状态，终止 PID 2326。确认旧后端消失后再次借出，触发 `invalidate` 并建立 PID 2328，查询返回 1 |
| recycle | 连接持有约 1.156 秒时 PID 2329 仍可查询。归还时保持打开，下一次借出换成 PID 2330，查询返回 1 |

`pool_timeout` 限制获取池连接的等待时间。容量实验只断言满载后的归还阶段会关闭一条连接，具体关闭哪个 PID 取决于归还顺序。`pool_recycle` 在借出时检查连接年龄，持有期间不会主动回收。参见 [SQLAlchemy 连接池文档](https://docs.sqlalchemy.org/en/20/core/pooling.html)。

`pool_pre_ping` 在借出时检查空闲连接。执行中的连接断开会向调用方报错，应用负责决定如何处理整笔事务。若当前账号无权终止目标后端，实验会报告 SQLSTATE 42501，权限保持原状。参见 [SQLAlchemy 断连处理](https://docs.sqlalchemy.org/en/20/core/pooling.html#disconnect-handling-pessimistic)和 [PostgreSQL 后端终止函数](https://www.postgresql.org/docs/17/functions-admin.html#FUNCTIONS-ADMIN-SIGNAL)。

新增 4 项真实集成测试覆盖六类行为，沿用上方的测试开关和命令。本轮 SQLAlchemy 6 项（3.67 秒）、原 PostgreSQL 集成及离线重试 28 项（14.62 秒）、SQLite 离线 76 项（7.71 秒）全部通过，累计 110 项，0 项跳过。另行核对关闭开关时 6 项跳过，启用后错误密码会导致认证失败。真实演示及测试后，库中业务表清单和带实验标识的连接清单与运行前一致。

## 第 5.6.3-3 步 · ORM 数据模型

在工程根目录运行，继续使用 `postgresql+psycopg`、现有 Engine 工厂、密码读取方式和集成测试开关。

```powershell
.\.venv\Scripts\python.exe .\03_sqlalchemy\orm_model_demo.py
```

[models.py](models.py) 使用声明式 ORM 定义四张表。业务 ID 为 TEXT，任务、工具调用及审批的状态集合和默认值沿用 [SQLite 基础表](../01_database_sql/schema.sql)。模型只覆盖本步指定字段。

| 实际表 | Inspector 核对项 |
|---|---|
| `users` | `pk_users(user_id)`，非空用户名及 `uq_users_username` |
| `diagnosis_tasks` | `pk_diagnosis_tasks(task_id)`，同 Schema 用户外键，状态及预算 CHECK，INTEGER 预算及 TIMESTAMP WITH TIME ZONE 创建时间 |
| `tool_calls` | `pk_tool_calls(id)`，同 Schema 任务外键，状态 CHECK，`uq_tool_calls_task_call(task_id, tool_call_id)`，非空 JSONB 参数和可空 JSONB 结果 |
| `approval_records` | `pk_approval_records(approval_id)`，同 Schema 任务外键和状态 CHECK |

任务联合索引实测为 `ix_diagnosis_tasks_user_created_desc(user_id, created_at DESC)` 和 `ix_diagnosis_tasks_user_status(user_id, status)`。DDL、外键和 ORM 查询通过 Engine 的 `schema_translate_map` 进入本轮 UUID Schema，Inspector 单独接收真实 Schema 名称。初始化事务提交后才进入清理范围。结束时删除模型表并以 PostgreSQL 默认的 RESTRICT 行为删除该 Schema。使用独立连接确认清理。参见 [SQLAlchemy Schema 名称转换](https://docs.sqlalchemy.org/en/20/core/connections.html#translation-of-schema-names)。

### PostgreSQL 17.12 实测

- 11 个非法样例被数据库拒绝。重复主键、用户名和任务内调用 ID 返回 `23505`。不存在的用户或任务外键返回 `23503`。负预算和三张表的非法状态返回 `23514`。空用户名返回 `23502`。回滚后原数据可读且保持一致，预算 0 可提交，不同任务各自保存了 `read` 调用 ID。
- 写入带 `+08:00` 的 `14:30`，新 Session 读回 `06:30 UTC`，时间点相同。包含中文、整数、布尔值及嵌套对象的 JSONB 参数完整往返。设置 `JSONB(none_as_null=True)` 后，Python `None` 写为 SQL NULL，`JSON.NULL` 写为 JSON `null`。两者在本实验中读回 Python `None`，因此用 `IS NULL` 和 `jsonb_typeof()` 区分数据库语义。参见 [SQLAlchemy JSON 类型说明](https://docs.sqlalchemy.org/en/20/core/type_basics.html#sqlalchemy.types.JSON)。
- `User.tasks` 与 `DiagnosisTask.user`、`DiagnosisTask.tool_calls` 与 `ToolCall.task`、`DiagnosisTask.approval_records` 与 `ApprovalRecord.task` 在对象赋值后双向同步。提交后，新 Session 从父子两侧读回关系并核对外键。
- 两个独立的新 Session 均读到 10 个用户、30 条任务，结果一致。默认懒加载 **11 次 SELECT**，`selectinload` **2 次 SELECT**。事件监听只覆盖读取，不计建表、数据准备或清理，并在结束后移除。

新增 4 项真实集成测试。SQLAlchemy 10 项通过（3.83 秒），原 PostgreSQL 集成及离线重试 28 项通过（11.75 秒），SQLite 离线 76 项通过（4.49 秒），累计 114 项通过，0 项跳过。命令行创建的两个 Schema 均已独立核对删除，演示和测试前后的 Schema 与普通关系目录一致。

`create_all()` 用于本轮新建实验表。现有表字段、约束或索引变更应由后续迁移流程处理。实验需要当前账号在 `agent_lab` 中具备建 Schema 权限；数据库失联或进程被强制终止时，清理可能未完成。查询次数反映本轮的 10 个用户样本。
