# Agent_Learning_Lab

本工程通过独立实验验证 AI Agent 开发中的技术问题。首个实验用 SQLite 跟踪诊断任务、工具调用和审批记录，验证数据库能否防止重复扣减预算、重复领取审批以及跨用户访问。

**第 5.4.8-8 步综合回归**（2026-12-13）已运行四个演示，76 项离线测试全部通过，耗时 2.14 秒。验收提交已归档为 `sqlite-lab-v1.0.0`。跨电脑恢复环境请使用 `main` 分支，依赖清单在该标签之后加入。

## 双轨学习

- **Agent_Learning_Lab** 用小实验验证单项技术，记录操作方法和结论。
- **STM32_Diagnostic_Agent** 是同级综合主工程，按实际业务需求集成技术。两个工程各自管理 Git 仓库和 Python 环境，实验不自动同步到主工程。

## 目录与学习内容

```text
Agent_Learning_Lab/
├── .gitignore
├── AGENTS.md
├── README.md
├── requirements-dev.txt
└── 01_database_sql/
    ├── README.md
    ├── schema.sql           四表约束
    ├── database.py          连接、外键与初始化
    ├── crud.py              增删改查、JOIN 与分组
    ├── index_demo.py        联合索引与查询计划
    ├── transaction_demo.py  预算预留与回滚
    ├── concurrency_demo.py  并发竞争与审批领取
    ├── security_demo.py     参数绑定、排序白名单与用户隔离
    └── tests/               五个离线测试模块
```

上图只列归档文件。虚拟环境、测试临时目录、缓存和本地实验数据库均由 Git 忽略。详见 [SQLite 实验记录与验收结果](01_database_sql/README.md)。

## 在另一台 Windows 电脑恢复环境

准备 Git 和 Python 3.13（本次使用 3.13.12），使用有权访问私有仓库的 GitHub 账号登录。在 PowerShell 中进入计划存放工程的父目录，执行以下命令。若已克隆，直接在工程根目录从创建虚拟环境开始。

```powershell
git clone https://github.com/u1306109814-maker/Agent_Learning_Lab.git
Set-Location .\Agent_Learning_Lab
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest .\01_database_sql\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

如果 `py -3.13` 未找到解释器，请用已安装的 Python 3.13 解释器路径创建环境，例如下方命令。虚拟环境和本地数据库不随 Git 同步。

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

本机已验证 Python 3.13.12、SQLite 3.50.4 和 pytest 9.2.0。SQLite 通过 Python 标准库 `sqlite3` 使用。若无法激活，可直接用 `.\.venv\Scripts\python.exe` 替换命令中的 `python`。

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

## 能力边界

当前成果是学习实验，尚不具备生产级 Agent 数据库服务所需的完整认证、授权、迁移和故障恢复能力。数据库事务能保护预留记录，无法单独保证外部工具恰好执行一次。

后续学习 PostgreSQL 时，需要重新验证行锁竞争、事务隔离、失败重试、时间类型和执行计划。SQLite 的单文件写入限制和实测耗时不能直接套用。详见 [实验文档中的 PostgreSQL 对照](01_database_sql/README.md#postgresql-学习对照)。

## 实验管理

每个技术主题使用独立的编号目录，在各自的 README 中维护目标、依赖、运行方式和验证结果。实验数据保留在本地，避免跨目录依赖。每次只进行指定的学习任务，不自动提交或推送。
