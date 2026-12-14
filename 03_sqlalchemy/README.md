# SQLAlchemy 基础连接实验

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
