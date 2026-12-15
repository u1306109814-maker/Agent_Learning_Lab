# Agent_Learning_Lab

本工程通过独立实验验证 AI Agent 开发中的技术问题。首个实验用 SQLite 跟踪诊断任务、工具调用和审批记录，验证数据库能否防止重复扣减预算、重复领取审批以及跨用户访问。

**第 5.4.8-8 步综合回归**（2026-12-13）已运行四个演示，76 项离线测试全部通过，耗时 2.14 秒。验收提交已归档为 `sqlite-lab-v1.0.0`。跨电脑恢复环境请使用 `main` 分支，依赖清单在该标签之后加入。

**第 5.5.8-1 步 PostgreSQL 综合验收**（2026-12-14）已在 PostgreSQL 17.12 逐个复现七个实验。回归共 104 项通过，含 SQLite 离线 76 项、PostgreSQL 真实集成 23 项及离线重试策略 5 项。归档准备见[交接记录](docs/交接记录.md)。

**第 5.6.9-1 步 SQLAlchemy 综合验收**（2026-12-15）覆盖 Engine、连接池、ORM 关系、同步与异步 Session、并发事务与故障恢复、Repository 与 Service，以及 Alembic 迁移。全量 **153 项通过，0 失败，0 跳过**。其中 71 项为真实 PostgreSQL 集成测试，82 项为离线测试。详见 [SQLAlchemy 实验](03_sqlalchemy/README.md)。

## 双轨学习

- **Agent_Learning_Lab** 用小实验验证单项技术，记录操作方法和结论。
- **STM32_Diagnostic_Agent** 是同级综合主工程，按实际业务需求集成技术。两个工程各自管理 Git 仓库和 Python 环境，实验不自动同步到主工程。

## 目录与学习内容

[PostgreSQL 连接与事务实验](02_postgresql/README.md) · [SQLAlchemy 与 Alembic 实验](03_sqlalchemy/README.md) · [交接记录](docs/交接记录.md)

```text
Agent_Learning_Lab/
├── .gitignore
├── AGENTS.md
├── README.md
├── requirements-dev.txt
├── .vscode/settings.json   Windows 工作区解释器配置
├── 01_database_sql/        SQLite 实验及离线测试
├── 02_postgresql/          PostgreSQL 七个实验及测试
├── 03_sqlalchemy/          ORM、事务、Repository、Service 及迁移
└── docs/交接记录.md
```

虚拟环境、测试临时目录、缓存和本地实验数据库均由 Git 忽略。各阶段的结构及验收见 [SQLite 实验](01_database_sql/README.md)和 [PostgreSQL 实验](02_postgresql/README.md)。

## 在另一台 Windows 电脑恢复环境

准备 Git 和 Python 3.13 或 3.12，使用有权访问私有仓库的 GitHub 账号登录。在 PowerShell 中进入计划存放工程的父目录。若已克隆，直接在工程根目录从创建虚拟环境开始。

```powershell
git clone https://github.com/u1306109814-maker/Agent_Learning_Lab.git
Set-Location .\Agent_Learning_Lab
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
New-Item -ItemType Directory -Force .pytest-user-tmp | Out-Null
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

示例使用 Python 3.13。如果本机用 3.12，可改为 `py -3.12 -m venv .venv`。没有 Python Launcher 时，直接使用本机解释器路径，例如下方命令。虚拟环境和本地数据库不随 Git 同步。

```powershell
& "$HOME\AppData\Local\Programs\Python\Python313\python.exe" -m venv .venv
```

## 在 Windows PowerShell 中启动

在工程根目录执行。已有 `.venv` 时直接激活并检查环境。

```powershell
.\.venv\Scripts\Activate.ps1
python -c "import sys, sqlite3; print(sys.executable); print(sys.version); print(sqlite3.sqlite_version)"
python -m pytest --version
```

最近一次全量验收使用 Python 3.13.12、SQLite 3.50.4、pytest 9.2.0、Psycopg 3.3.10、SQLAlchemy 2.0.59、Alembic 1.20.1 和 PostgreSQL 17.12。换电脑或基础解释器路径发生变化时，使用当地可用解释器重建 `.venv`。Windows VS Code 工作区设置引用相对路径 `.venv/Scripts/python.exe`。SQLite 通过标准库 `sqlite3` 使用。若无法激活，可直接调用 `.\.venv\Scripts\python.exe`。

激活后运行 `python` 进入交互解释器，用 `exit()` 退出。结束学习时执行 `deactivate` 退出虚拟环境。

## 重现 SQLite 验收

从工程根目录依次运行。四个演示和测试自行创建临时库，无需先运行 `database.py`。基础 CRUD 通过测试验证。

```powershell
.\.venv\Scripts\python.exe .\01_database_sql\index_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\transaction_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\concurrency_demo.py
.\.venv\Scripts\python.exe .\01_database_sql\security_demo.py
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

仅当需要持久化练习库时，运行 `.\.venv\Scripts\python.exe .\01_database_sql\database.py`。它会创建或补齐 `01_database_sql/agent.db` 的表。基础 CRUD 未指定路径时会访问这个文件。

## PostgreSQL 集成测试

SQLite 的 76 项测试离线运行。PostgreSQL 套件单独运行，需要 PostgreSQL 17 实验库、`AGENT_LAB_PG_TEST=1` 和进程环境变量 `PGPASSWORD`。详见[环境配置及测试命令](02_postgresql/README.md#postgresql-集成测试)。

第 5.5.6 节使用 Windows `spawn` 进程验证预算预留、重复调用及审批执行准入。详见[多进程实验说明](02_postgresql/README.md#第-556-节--多进程预算及审批并发验证)。

## 全量回归

按 [PostgreSQL 实验说明](02_postgresql/README.md#postgresql-集成测试)准备 PostgreSQL 17 实验库，并在当前 PowerShell 进程中设置本机 `PGPASSWORD`。使用 `requirements-dev.txt` 安装固定版本。分目录执行可保持各阶段各自的测试夹具及导入范围。

```powershell
.\.venv\Scripts\python.exe -m pip check
$env:AGENT_LAB_PG_TEST = "1"
foreach ($suite in "01_database_sql", "02_postgresql", "03_sqlalchemy") {
    .\.venv\Scripts\python.exe -m pytest ".\$suite\tests" -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
    if ($LASTEXITCODE -ne 0) { throw "测试失败：$suite" }
}
```

Repository 接收调用方传入的 Session，Service 管理事务并返回普通数据。迁移演示从 UUID Schema 中的初始版本开始，执行升级、回退、再次升级和结构检查。运行入口及迁移版本见 [SQLAlchemy 实验](03_sqlalchemy/README.md)。

## 能力边界

当前成果是学习实验，尚不具备生产级 Agent 数据库服务所需的完整认证、授权、迁移和故障恢复能力。数据库事务能保护预留记录，无法单独保证外部工具恰好执行一次。

PostgreSQL 阶段已完成连接、CRUD、事务与并发验证。角色与权限管理仅完成理论学习。SQLAlchemy 迁移仅在实验 Schema 中验证，删列回退会丢失该列的历史值。工具结果未知及提交响应丢失采用应用层故障注入。

## 实验管理

每个技术主题使用独立的编号目录，在各自的 README 中维护目标、依赖、运行方式和验证结果。实验数据保留在本地，避免跨目录依赖。每次只进行指定的学习任务，不自动提交或推送。
