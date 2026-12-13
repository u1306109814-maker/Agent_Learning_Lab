# 01 数据库与 SQL

## 第 5.4.8-8 步 · 综合验收记录

本实验用四张表验证诊断任务的持久化、查询、预算预留、审批执行准入和用户隔离。2026-12-13 在 Windows 上使用 Python 3.13.12、SQLite 3.50.4 和 pytest 9.2.0 完成回归。**76 项全部通过，耗时 2.14 秒**。以下各分步章节保留当时的测试数量和性能读数，首次 Git 归档等待人工确认。

### 目录与代码导航

本目录包含下列脚本、建表文件、本 README 和 `tests/`。本地的 `agent.db` 及缓存不纳入归档。

| 代码入口 | 已验证的知识点 | 对应测试 |
| --- | --- | --- |
| [schema.sql](schema.sql)、[database.py](database.py) 的 `get_connection`、`init_db` | 按连接启用外键，四表约束、默认值、重复初始化和建表失败回滚 | [test_database.py](tests/test_database.py) · 36 项 |
| [crud.py](crud.py) 的 `list_user_tasks`、`count_task_tool_calls` 等 | 参数化增删改查、稳定排序、内外连接、分组及零调用任务计数 | [test_crud.py](tests/test_crud.py) · 8 项 |
| [index_demo.py](index_demo.py) 的 `compare` | 五组索引、最左前缀、临时排序和完整结果一致性 | 脚本自检，单独运行 |
| [transaction_demo.py](transaction_demo.py) 的 `reserve_tool_call` | 条件 UPDATE 和 INSERT 同事务提交，异常后回滚并关闭连接 | [test_transaction.py](tests/test_transaction.py) · 7 项 |
| [concurrency_demo.py](concurrency_demo.py) 的 `run_race`、`claim_approval`、`claim_and_reserve` | 线程和进程竞争、联合唯一约束、锁等待与审批条件更新 | [test_concurrency.py](tests/test_concurrency.py) · 9 项 |
| [security_demo.py](security_demo.py) 的三个 owned 接口 | 在查询和更新中检查归属，限制排序结构、状态与数量 | [test_security.py](tests/test_security.py) · 16 项 |

### 复现命令

在工程根目录使用 PowerShell。演示和测试使用独立临时库，不需要初始化持久库。若要手动练习写入本地库，请另行参阅第 5.4.8-2 步。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\index_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\transaction_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\concurrency_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\security_demo.py
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

### 本次复核结果

| 顺序 | 实测结果 |
| --- | --- |
| 1. 索引 | 1,000 个用户、100,000 条任务。五阶段四组结果一致。Q2 从无额外索引的 6.3289 ms 降至两列索引 0.0285 ms，三列索引 0.0250 ms 且不再临时排序。耗时为本机中位数。 |
| 2. 事务 | 预算 8 → 7，记录 0 → 1。再次插入重复编号后回滚，仍为 7 和 1。 |
| 3. 并发 | 10 线程、10 进程各有 3 次成功、7 次预算不足。重复编号各只成功 1 次。4 个进程中仅 1 个取得审批。联合事务在预算不足和插入冲突时均恢复原状态。 |
| 4. 用户隔离 | 他人任务和不存在的任务均返回 None，越权更新返回 False，原状态未改变。特殊字符按字面匹配，非法排序参数被拒绝。 |

验收前后以只读方式检查实际库。四张表均为 0 行，6 个索引均由约束自动生成，结构与用 `schema.sql` 新建的临时库相同。完整性检查返回 `ok`，外键检查无违规。文件 SHA-256 前后一致，为 `E438F4803212EEC627C737B4F9E07385B2F02256694BA5C8629BD754A6ED1DBD`。

### 能力边界

本目录是学习实验，未实现生产级 Agent 数据库服务。只有三个用户隔离接口检查模拟身份，基础 CRUD 和预算、审批函数依赖可信调用方。审批领取只约束同一审批 ID，提交后崩溃的恢复和外部工具恰好执行一次均未验证。并发结论限于本次单机竞争场景。建表逻辑不负责已有表的版本迁移。

### PostgreSQL 学习对照

以下为后续验证要点，本次未安装或运行 PostgreSQL。

| 主题 | 需要重新验证的内容 |
| --- | --- |
| 并发与隔离 | SQLite 单文件同时只有一个写事务。PostgreSQL 可使用[行级锁](https://www.postgresql.org/docs/current/explicit-locking.html)，应分别测试同一任务与不同任务的竞争，结合[隔离级别](https://www.postgresql.org/docs/current/transaction-iso.html)验证序列化失败后的整笔事务重试。 |
| 类型与约束 | 保留非负预算约束，重新审查 SQLite 的 `typeof` 检查。把 UTC 文本时间映射到合适的[时间类型](https://www.postgresql.org/docs/current/datatype-datetime.html)，核对时区转换和显示。 |
| 驱动与事务 | 按所选驱动确认参数占位符、事务开始时机、错误后回滚和连接释放方式。不要照搬 sqlite3 的 PRAGMA 和异常码。 |
| 查询计划 | 用 PostgreSQL 的 [EXPLAIN](https://www.postgresql.org/docs/current/using-explain.html) 重新对比估算行数和扫描方式。`EXPLAIN ANALYZE` 会执行语句，涉及写入时应隔离实验数据。 |

## 第 5.4.8-7 步 · 参数化查询、动态排序与用户数据隔离

### 审查与复用

[crud.py](crud.py) 已使用 `?` 绑定外部数据值。基础 `get_task` 和 `update_task_status` 只按任务 ID 定位，不能直接作为用户授权接口。`list_user_tasks` 已能按用户筛选并稳定排序，但调用方可传入任意用户 ID，且没有数量上限。

[security_demo.py](security_demo.py) 复用 `crud._connection` 的事务与连接释放逻辑。无状态筛选且采用默认排序时，校验后复用 `crud.list_user_tasks`。原有基础 CRUD 函数保持不变。

### 身份与查询规则

演示端通过 `ContextVar` 模拟可信认证上下文，调用结束后恢复原身份。三个函数均不接受用户 ID 参数，身份缺失时抛出 `PermissionError`。上下文本身不验证身份。实际接入时，应由可信应用代码设置身份并选择数据库路径，不让模型或请求参数控制这两项。本实验没有实现登录、JWT 或完整权限系统。

| 函数 | 访问规则与结果 |
| --- | --- |
| `get_owned_task(task_id, db_path)` | 同时匹配任务 ID 和当前用户 ID。返回任务字典，未找到或无权访问均返回 None |
| `update_owned_task_status(task_id, status, db_path)` | 在同一条 UPDATE 中检查归属，提交成功且匹配一行才返回 True。未找到或无权访问均返回 False |
| `list_owned_tasks(db_path, *, status=None, sort_by="created_at", direction="DESC", limit=10)` | 始终按当前用户过滤，可附加状态筛选，返回字典列表 |

```sql
SELECT * FROM diagnosis_tasks WHERE task_id = ? AND user_id = ?;
UPDATE diagnosis_tasks SET status = ? WHERE task_id = ? AND user_id = ?;
```

参数绑定让任务编号中的引号、分号等字符只作为数据参与匹配。用户隔离由 SQL 中的归属条件保证。排序列名和方向属于 SQL 结构，只从固定映射取出，禁止直接拼接外部字符串。

- 状态筛选和更新接受表中规定的六种任务状态。省略筛选时返回当前用户的全部状态。
- 排序列限于 `created_at`、`task_id`、`status`，方向严格限定为 `ASC` 或 `DESC`。按时间或状态排序时，同值再按任务 ID 同方向排序。
- 数量限 0 到 100 的整数，0 返回空列表。拒绝布尔值、字符串、小数和越界整数。非法选项抛出 `ValueError`。

### 运行与结果

在工程根目录执行以下 PowerShell 命令。演示使用独立临时文件库，[测试](tests/test_security.py) 使用 pytest 的 `tmp_path`。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\security_demo.py
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests\test_security.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

实测 u1 可读取自己的 t1，查询他人任务或不存在的任务均得到 None。跨用户更新返回 False，独立复核确认原状态仍为 pending。含特殊字符的编号 `O'Brien;--` 可精确匹配，非法排序字段和方向均被拒绝。

专项 **16 passed in 0.22s**，全量 **76 passed in 2.18s**。测试切换两位用户的身份，核对筛选、排序和数量边界，并用新连接比较拒绝操作前后的全部任务字段。实际 `agent.db` 的 SHA-256 保持不变。

## 第 5.4.8-6 步 · 并发预算扣减与人工审批准入

在工程根目录运行 [并发演示](concurrency_demo.py)、[专项测试](tests/test_concurrency.py) 和全量回归。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\concurrency_demo.py
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests\test_concurrency.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

### 实验条件

每组使用新的临时文件库。组内所有线程或进程共享文件路径，各自建立连接。任务初始为 `running`，审批初始为 `approved`。进程使用 Windows 的 `spawn` 启动方式，入口由 `if __name__ == "__main__"` 保护。所有参与者通过 Barrier 后开始竞争，无应用层全局锁。

屏障等待上限为 20 秒，整组工作线程或进程共用 40 秒的等待期限。复用现有连接的 SQLite 锁等待时间，实测 `PRAGMA busy_timeout` 为 5000 毫秒。业务函数传播数据库异常，演示在统计结果时单列 SQLite 错误名。锁冲突与预算不足分别处理。

### 实测竞争结果

每组初始预算为 3。重复申请使用不同记录主键、相同的任务 ID 和工具调用编号。结束后重新连接查询最终状态。

| 场景 | 成功 | 失败及原因 | 剩余预算 | 审批状态 | reserved 记录 |
| --- | ---: | --- | ---: | --- | ---: |
| 10 线程，不同编号 | 3 | 7 次预算不足 | 0 | approved | 3 |
| 10 进程，不同编号 | 3 | 7 次预算不足 | 0 | approved | 3 |
| 10 线程，相同编号 | 1 | 9 次联合唯一冲突 | 2 | approved | 1 |
| 10 进程，相同编号 | 1 | 9 次联合唯一冲突 | 2 | approved | 1 |
| 4 进程领取同一审批 | 1 | 3 次未取得资格 | 3 | executing | 0 |

预算实验直接调用 [reserve_tool_call](transaction_demo.py)。一条 UPDATE 同时判断任务状态和预算并扣减，只有成功更新一行才插入记录。重复请求触发 `UNIQUE(task_id, tool_call_id)` 时，事务回滚本次扣减，因此 10 次相同请求最终只消耗 1 单位预算。

### 审批与联合事务

`claim_approval` 只负责领取审批。以下语句绑定 `("executing", approval_id, task_id, "approved")`，仅在影响一行且事务成功提交后返回 True。

```sql
UPDATE approval_records SET status = ?
WHERE approval_id = ? AND task_id = ? AND status = ?
```

`claim_and_reserve` 在一个事务中先领取与任务匹配的审批，再调用从原函数提取的 `reserve_in_transaction`。它复用当前连接，不自行提交。审批未取得时不扣款，预算不足时主动回滚，插入异常时连接上下文回滚并传播异常。

| 联合事务 | 预算变化 | 审批变化 | reserved 记录变化 |
| --- | --- | --- | --- |
| 成功 | 3 → 2 | approved → executing | 0 → 1 |
| 预算不足 | 0 → 0 | approved → approved | 0 → 0 |
| 重复调用编号 | 2 → 2 | approved → approved | 1 → 1 |

冲突场景先成功预留一次作为基线。专项测试还验证了失败后换编号可以重试、成功领取后无法再次领取，以及另一个连接持有写锁时，竞争连接等待 50 毫秒后抛出 `SQLITE_BUSY`，数据不变。

### 验证范围

SQLite 对同一个数据库文件同一时刻只允许一个写事务。即使修改不同行，写入者也需要轮流取得写入资格。PostgreSQL 支持行级锁，修改不同行的事务通常可以并行写入。本实验不能据此推断 PostgreSQL 的并发性能。

本步只验证数据库内的预算预留和审批执行准入。提交后进程仍可能在外部调用之前或之后崩溃，数据库无法单独保证外部 MCP 工具恰好执行一次。本实验未调用外部工具。

实测专项 **9 passed in 1.55s**，全量 **60 passed in 1.85s**。实际 `agent.db` 的 SHA-256 在实验前后保持一致。

## 第 5.4.8-5 步 · 预算预留与工具记录的事务原子性

一次预留成功后，指定任务的预算减少 1，工具调用表新增一条 `reserved` 记录。插入失败时，预算和记录都保持原状。

### 运行演示与测试

在工程根目录运行以下 PowerShell 命令。演示使用自动清理的临时目录，测试使用 pytest 的 `tmp_path`，均不访问实际 `agent.db`。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\transaction_demo.py
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests\test_transaction.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

### 事务边界

[transaction_demo.py](transaction_demo.py) 中的 `reserve_tool_call(task_id, record_id, tool_call_id, tool_name, db_path)` 要求显式传入数据库路径。每次调用通过 `get_connection` 建立连接并执行 `BEGIN`，先用一条条件更新判断资格并扣减预算。

```sql
UPDATE diagnosis_tasks
SET remaining_budget = remaining_budget - ?
WHERE task_id = ? AND status = ? AND remaining_budget > ?
```

绑定参数为 `(1, task_id, "running", 0)`。任务 ID 是主键，因此最多更新一行。

- 影响 0 行时，在同一事务中查询任务状态以区分原因，主动回滚后返回 `task_not_found`、`task_not_running` 或 `insufficient_budget`。若状态和预算同时不符合要求，优先报告状态问题。
- 影响 1 行时，用同一连接插入工具记录。两次写入都成功后，退出 `with conn` 提交事务，函数返回 `reserved`。
- SQL 异常触发 `with conn` 回滚，异常继续传播。外层 `closing` 关闭连接。演示入口捕获并展示预期的联合唯一约束错误。

### 实测结果

每次读取都重新连接数据库。第二次调用更换记录主键，但重复使用同一任务的 `call1`，触发 `UNIQUE(task_id, tool_call_id)`。

| 场景 | 剩余预算（前 → 后） | 工具记录数（前 → 后） |
| --- | --- | --- |
| 首次预留并提交 | 8 → 7 | 0 → 1 |
| 重复登记，插入失败并回滚 | 7 → 7 | 1 → 1 |

[专项测试](tests/test_transaction.py) 实测 **7 passed in 0.09s**，全量 **51 passed in 0.48s**。覆盖成功提交、零预算、任务不存在、非运行状态、联合唯一冲突、主键冲突，以及异常后的回滚、连接释放和重试。失败路径的 SQL 跟踪记录为 `BEGIN → UPDATE → INSERT → ROLLBACK`。本步仅验证单次事务的原子性。

## 第 5.4.8-4 步 · 联合索引与 EXPLAIN QUERY PLAN

在工程根目录运行 [index_demo.py](index_demo.py)。无需预先初始化 `agent.db`。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\index_demo.py
```

脚本显式传入空文件名创建 SQLite 私有临时库，加载现有 `schema.sql`，连接关闭后临时库自动删除。各阶段保留主键和唯一约束自带的索引，每次先移除上阶段的 `idx_demo`，再按下表创建至多一个额外索引。

### 数据与测量方法

SQLite 3.50.4，随机种子 5484。1,000 个用户，100,000 条任务。每批两条任务共用随机用户和时间，时间分布在 2026 年 1 月 1 日起的 90 天内，便于验证同一秒内的排序。实测 running 2,019 条（2.019%），completed 64,639 条，failed 12,103 条，pending 10,117 条，cancelled 6,118 条，pending_approval 5,004 条。

| 查询 | 固定条件 | 返回行数 |
| --- | --- | ---: |
| Q1 | 按主键查 t050000 | 1 |
| Q2 | u0000 最近 20 条，按 created_at DESC、task_id DESC 排序 | 20 |
| Q3 | u0000 的 running 任务 | 2 |
| Q4 | 全部 running 任务 | 2,019 |

各查询预热 2 次，使用 `time.perf_counter()` 测量 9 次并取中位数。耗时包含执行和取回全部结果，不包含建索引、EXPLAIN 或结果比较。各阶段均与 A 的完整结果一致。Q2 逐行比较顺序，其余查询排序后比较全部字段并保留重复行。

### 实测耗时（毫秒）

| 阶段 | 唯一额外索引的字段 | Q1 | Q2 | Q3 | Q4 |
| --- | --- | ---: | ---: | ---: | ---: |
| A | 无 | 0.0038 | 5.4938 | 5.3803 | 8.5223 |
| B | user_id, created_at DESC | 0.0022 | 0.0300 | 0.0116 | 7.7323 |
| C | user_id, created_at DESC, task_id DESC | 0.0023 | 0.0233 | 0.0142 | 7.5778 |
| D | user_id, status | 0.0029 | 0.0464 | 0.0034 | 7.6016 |
| E | status, user_id | 0.0024 | 5.3838 | 0.0060 | 6.4527 |

### 查询计划与最左前缀

Q1 在五个阶段都显示 `SEARCH diagnosis_tasks USING INDEX sqlite_autoindex_diagnosis_tasks_1 (task_id=?)`。TEXT 主键已提供查找索引，不需要另建相同索引。

下表中“扫描”对应 `SCAN diagnosis_tasks`，“查找”对应 `SEARCH diagnosis_tasks USING INDEX idx_demo`，括号内是实际参与索引定位的列。

| 阶段 | Q2 最近任务 | Q3 用户和状态 | Q4 仅状态 |
| --- | --- | --- | --- |
| A | 扫描，临时排序 | 扫描 | 扫描 |
| B | 查找(user_id)，末项临时排序 | 查找(user_id) | 扫描 |
| C | 查找(user_id)，无临时排序 | 查找(user_id) | 扫描 |
| D | 查找(user_id)，临时排序 | 查找(user_id, status) | 扫描 |
| E | 扫描，临时排序 | 查找(status, user_id) | 查找(status) |

**为什么 Q2 多加一列？** A 和 D 显示 `USE TEMP B-TREE FOR ORDER BY`。B 已按用户定位并按时间倒序读取，但同一时间的多条记录仍要按任务 ID 倒序排列，因此出现 `USE TEMP B-TREE FOR LAST TERM OF ORDER BY`。C 把 `task_id DESC` 放在同一联合索引末尾，消除了这一步。稳定顺序由 SQL 的 ORDER BY 保证，增加索引列只影响取得这个顺序的代价。

**索引能否复用？** 联合索引先按第一列排列，第一列相同时再按第二列排列。Q3 对两列都有等值条件，D 和 E 都能用两列定位。D 的最左列还可供 Q2 按用户筛选，E 的最左列则可供 Q4 按状态筛选。B 和 C 对 Q3 只能先找用户，再过滤状态。

本次未运行 `ANALYZE`。数据分布、统计信息及 SQLite 版本可能改变优化器的选择，不能据此认定缺少最左列时一定扫描全表。缓存和系统负载会影响耗时。Q4 即使走索引仍需读取并返回 2,019 条完整记录，不能把计划变化等同于固定的加速倍数。

原有离线回归测试实测 **44 passed in 0.41s**，命令见下方“离线测试”。实际 `agent.db` 及三个既有源码文件的 SHA-256 在实验前后均未变化。

## 第 5.4.8-3 步 · CRUD、JOIN 与分组统计

[crud.py](crud.py) 复用已有连接函数和表结构。使用前先初始化数据库。各函数的最后一个参数 `db_path` 默认为本目录的 `agent.db`，也可以指定其他已初始化的数据库文件。这些函数用于学习 SQL，未实现用户授权检查。

| 函数（省略 db_path） | SQL 用法及返回结果 |
| --- | --- |
| `create_user(user_id, username)` | INSERT 新增用户 |
| `create_task(task_id, user_id, device_id)` | INSERT 新增任务，沿用默认状态和预算 |
| `get_task(task_id)` | WHERE 按主键查一行，返回字典或 None |
| `update_task_status(task_id, status)` | UPDATE 按任务主键更新，返回匹配行数 |
| `add_tool_call(record_id, task_id, tool_call_id, tool_name)` | INSERT 新增调用，状态默认 reserved |
| `delete_tool_call(record_id)` | DELETE 按 tool_calls.id 删除，返回删除行数 |
| `list_user_tasks(user_id, limit=10)` | WHERE 筛选用户，ORDER BY created_at DESC, task_id DESC 稳定排序，LIMIT 限制行数 |
| `count_completed_tasks()` | WHERE 筛选 completed，GROUP BY user_id，返回 user_id 和 completed_count |
| `list_failed_tasks()` | INNER JOIN 按 user_id 关联用户，返回失败任务字段和 username |
| `count_task_tool_calls()` | LEFT JOIN 按 task_id 关联调用，返回 task_id 和 tool_call_count |

多行查询返回字典列表。历史任务的 limit 必须是非负整数，0 返回空列表。相同时间按任务 ID 倒序只保证顺序稳定，不能推断同一秒内的实际创建先后。

两个统计查询对零条记录的处理不同。已完成任务先筛选再分组，因此没有已完成任务的用户不会出现。工具调用统计从任务表出发，LEFT JOIN 保留没有调用的任务。此时右表的 `c.id` 为 NULL，`COUNT(c.id)` 得到 0，若换成 `COUNT(*)` 则会误计为 1。

所有外部值通过 `?` 绑定。每次函数调用单独打开连接，写入成功后提交，失败时回滚并传播异常，最后关闭连接。多个函数调用各自提交，不共享事务。

### 离线测试

在工程根目录执行以下 PowerShell 命令。每次运行使用独立的临时目录，并禁用 pytest 缓存。

```powershell
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

本步实测 **44 passed in 0.42s**。原有 36 项全部通过，[新增 8 项](tests/test_crud.py) 覆盖创建和查询、定向更新、调用记录增删、排序与限制、分组统计、两种 JOIN，以及异常回滚和连接释放。测试使用 `tmp_path`，实际 `agent.db` 的 SHA-256 在测试前后保持一致。

## 第 5.4.8-2 步 · 初始化与约束验证

在工程根目录使用 PowerShell 运行以下命令。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\database.py
git check-ignore -v 01_database_sql/agent.db
```

默认数据库为本目录下的 `agent.db`，路径由 `database.py` 所在目录决定。初始化会输出实际路径和表名。重复运行只创建缺失的表，保留原有数据，也不会迁移已有表结构。数据库文件由根目录的 `*.db` 规则忽略。

### 表与约束

所有主键均为非空 TEXT，所有表的 `created_at` 默认使用 SQLite 的 `CURRENT_TIMESTAMP`（UTC）。除 `tool_calls.result` 外，所有字段均为非空。

| 表 | 主要约束 |
| --- | --- |
| users | 用户名唯一 |
| diagnosis_tasks | 引用用户，状态默认 pending，预算默认 8，存储值必须是非负整数 |
| tool_calls | 引用任务，状态默认 reserved，同一任务内的 tool_call_id 唯一 |
| approval_records | 引用任务，状态默认 pending |

三类状态的允许值分别在 [schema.sql](schema.sql) 中用 CHECK 限定。SQLite 会先尝试类型转换，因此可无损转换为整数的值（如 `'8'`）可以写入，存储为整数。小数、无法转换的文本、负数及 NULL 会被拒绝。

### 连接与事务

[database.py](database.py) 的 `get_connection(db_path)` 每次创建新连接，在事务开始前启用外键检查。调用方负责关闭连接。

`init_db(db_path)` 使用 Python sqlite3 的传统事务控制模式。由于 `executescript()` 在执行前可能提交已有事务，初始化把 `BEGIN` 放在脚本开头。四条建表语句全部成功后，`with conn` 提交事务。发生异常时回滚并继续抛出异常，外层 `closing` 关闭连接。

### 验证结果

[测试文件](tests/test_database.py) 使用 `tmp_path` 创建独立数据库。36 项测试通过，覆盖合法插入、重复初始化、外键逐连接生效、主键、唯一与联合唯一、非空、预算、状态和默认值。故意在第二条建表语句中触发错误的测试也验证了回滚与连接关闭。

## 阶段复习问题

| 主题 | 已完成实验的复习问题 |
| --- | --- |
| 表结构及约束 | 主键、外键、唯一和非空约束如何限制写入？ |
| CRUD、JOIN 及分组统计 | 如何增删改查记录、关联多张表并按组统计结果？ |
| 索引及查询计划 | 为相同查询添加索引前后，查询计划有什么变化？ |
| 事务提交与回滚 | 多次写入成功提交或中途失败回滚后，哪些数据会保留？ |
| 并发预算扣减 | 多个请求同时扣减时，如何防止预算超支？ |
| 人工审批准入 | 未获批准的操作如何被拦截？重复审批如何避免重复执行？ |
| SQL 注入防护及用户数据隔离 | 参数绑定如何处理恶意输入？如何限制用户只能读写自己的数据？ |
