# FastAPI 模拟诊断服务

从第 6.2.7 节的内存诊断 API 增量接入 PostgreSQL，在第 6.3.6 节验证异步接口、依赖注入和资源生命周期。FastAPI 定义应用和接口，Uvicorn 在本机接收 HTTP 请求。ASGI 是服务器与应用的接口规范。

| 模块 | 职责 |
|---|---|
| `diagnosis_api/main.py` | 创建应用，绑定 Lifespan，注册路由及异常处理器 |
| `diagnosis_api/routes.py` | 定义健康检查和诊断路由，声明接口参数、状态码及文档 |
| `diagnosis_api/schemas.py` | 定义 Pydantic 请求、公开响应与错误模型 |
| `diagnosis_api/service.py` | 管理状态规则、短事务和模拟诊断，同时保留测试用内存实现 |
| `diagnosis_api/database.py`、`dependencies.py` | 建立进程内 Engine／SessionFactory，提供请求级 Session 与 Service |
| `diagnosis_api/models.py`、`repository.py` | 定义独立诊断表和数据库访问 |
| `diagnosis_api/domain_errors.py`、`exceptions.py` | 定义独立业务异常并映射为 HTTP 错误 |
| `tests/` | HTTP 契约、依赖与 Lifespan、执行线程、真实 PostgreSQL 和双 Worker 验证 |

## 启动

数据库连接沿用 `127.0.0.1:5432/agent_lab` 和 `agent_user`。在同一个 PowerShell 终端输入该账号的现有密码、初始化 Schema 并启动服务。密码输入会隐藏，`PGPASSWORD` 仅设置在当前进程环境中。新打开的终端需要重新设置。从工程根目录初始化一次，记住所生成的 Schema 名称。初始化另建 UUID Schema 和一张 `diagnoses` 表，并插入三个样本。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if (-not $env:PGPASSWORD) {
    $env:PGPASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host '请输入 PostgreSQL agent_user 的密码' -AsSecureString)).Password
}
if (-not $env:PGPASSWORD) { throw '未输入 PostgreSQL 密码' }
Push-Location .\04_fastapi
try {
    $env:FASTAPI_LAB_SCHEMA = & ..\.venv\Scripts\python.exe -m diagnosis_api.database init
    if ($LASTEXITCODE -ne 0) { throw 'Schema 初始化失败' }
} finally {
    Pop-Location
}
.\.venv\Scripts\python.exe -m uvicorn diagnosis_api.main:app --app-dir .\04_fastapi --loop diagnosis_api.database:selector_loop --host 127.0.0.1 --port 8000
```

双 Worker 使用同一已初始化 Schema。每个 Worker 单独创建 Engine。

```powershell
.\.venv\Scripts\python.exe -m uvicorn diagnosis_api.main:app --app-dir .\04_fastapi --loop diagnosis_api.database:selector_loop --host 127.0.0.1 --port 8000 --workers 2
```

停止服务后，如需结束本轮实验，在 `04_fastapi` 目录执行 `..\.venv\Scripts\python.exe -m diagnosis_api.database drop --schema $env:FASTAPI_LAB_SCHEMA`。清理命令只接受明确指定的本实验 UUID Schema。

访问 [Swagger UI](http://127.0.0.1:8000/docs)、[ReDoc](http://127.0.0.1:8000/redoc) 或 [OpenAPI](http://127.0.0.1:8000/openapi.json)。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/health` | 查看存活状态，返回 200 |
| POST | `/api/v1/diagnoses` | 登记任务，返回 202 和 pending |
| GET | `/api/v1/diagnoses` | 按 status 筛选，再应用 limit 和 offset，返回 200 |
| GET | `/api/v1/diagnoses/{task_id}` | 读取任务，返回 200 或 404 |
| POST | `/api/v1/diagnoses/{task_id}/cancel` | 取消任务，返回 200、404 或 409 |

创建请求需提供 1–64 字符的 `device_id` 和 1–500 字符的 `question`。`timeout` 范围为 1–120 秒，默认 30。`enable_mcp` 默认 false。`limit` 范围为 1–100，默认 20。`offset` 从 0 开始。初始样本 T001、T002、T003 分别为 running、completed、failed。

```powershell
$base = 'http://127.0.0.1:8000/api/v1/diagnoses'
Invoke-RestMethod -Method Post -Uri $base -ContentType 'application/json' -Body '{"device_id":"STM32-01","question":"Check UART"}'
Invoke-RestMethod -Uri "${base}?status=pending&limit=5&offset=0"
curl.exe -i "$base/T999"
curl.exe -i -X POST "$base/T002/cancel"
```

不存在的任务返回 404。业务状态冲突为 409，格式校验失败为 422。422 的 details 仅包含出错位置和类型。

```json
{
  "error_code": "TASK_NOT_FOUND",
  "message": "诊断任务不存在",
  "details": null
}
```

## 测试与范围

```powershell
.\.venv\Scripts\python.exe -m pytest .\04_fastapi\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

设置 `AGENT_LAB_PG_TEST=1` 并提供 `PGPASSWORD` 启用真实数据库与 Worker 测试。测试自行创建、删除并独立确认每个 UUID Schema，日常契约测试通过 `dependency_overrides` 注入内存 Service。

Lifespan 在启动时验证表可访问，将 Engine 与 SessionFactory 放入 `app.state`，并在退出或初始化失败后释放连接池。依赖链为 SessionFactory → 请求 Session → Service，Repository 通过参数持有同一 Session。Service 在短事务中完成写入与提交，`yield` 依赖关闭 Session。每个进程最多有 2 条池连接，双 Worker 应用池上限为 4 条。

202 只表示记录已提交。独立协程 `run_simulated_diagnosis()` 可领取 pending 任务，结束第一个短事务后等待模拟结果，再用新 Session 保存结果。条件更新仅允许 running → completed，取消状态会保留。模拟执行由测试或调用方显式触发，执行中断可能留下 running 状态，当前没有任务恢复机制。`timeout` 和 `enable_mcp` 仍为记录字段。列表按数据库分配的 ID 排序，并发写入期间 offset 分页会随数据变化。

Swagger 人工验收可登记新任务并使用返回的 ID 查询，随后取消该任务。检查 T002 的取消返回 409、T003 的查询返回 200，以及非法 limit 返回 422。公开响应会过滤内部字段和模拟执行结果。

## 第 6.3.6-2 步验收

FastAPI 28 项通过，其中保留 17 项契约测试，新增 11 项。SQLite 76 项、PostgreSQL 28 项、SQLAlchemy 49 项和 Redis 40 项全部通过。合计 **221 项通过，0 失败，0 跳过**。

同步路由及 `asyncio.to_thread` 探针在其他线程等待，事件循环可以先执行释放回调。直接调用同步阻塞函数的异步路由由外部线程释放，事件循环回调只能在阻塞调用返回后执行。测试核对线程 ID 和事件顺序。

真实数据库测试在 INSERT 已 flush 后注入异常，独立 Session 确认未提交记录不可见，连接已归还。模拟等待期间连接借出数为 0。成功分支保存模拟结果，已取消分支保持 cancelled。

双 Worker 专项在 Windows 下用两个 spawn 进程各运行一个 Uvicorn Server，并共用一个真实监听套接字。实测 PID 41184 和 38356 对应 PostgreSQL 后端 6479 和 6480。一个 Worker 登记后，另一个 Worker 可见同一记录。并发取消后状态一致，两个 Worker 正常退出时原池借出与空闲连接均为 0。探针只在测试应用注册。全量回归结束后，独立查询确认未遗留本实验 Schema 或数据库连接。

## 第 6.2.7 节历史验收

使用 Python 3.13、FastAPI 0.168.3、Uvicorn 0.58.0、Pydantic 2.14.4、httpx 0.29.0 和 pytest 9.2.0 完成验收。已有结果为 **210 项通过，0 失败，0 跳过**，其中 FastAPI 接口测试 17 项，原有实验回归 193 项。真实 Uvicorn 启动、健康检查、任务登记和文档路由均已验证，Swagger UI 人工验收通过。

接口测试通过时有一条 `StarletteDeprecationWarning`。当前 Starlette 的 `TestClient` 已弃用 httpx 后端，并提示迁移至 httpx2。本节按现有依赖约定保留 httpx，后续升级测试客户端时需重新验证兼容性。

## 第 6.3.6-3 步最终验收

沿用第 6.3.6-2 步实测结果。16 项工程实践目标已验收，FastAPI 专项 28 项，全工程 **221 项通过、0 失败、0 跳过**。真实 PostgreSQL、Redis 回归及 Swagger UI 人工验证通过。实际多 Worker 验证使用 **2 个真实 Uvicorn Worker 进程**，验证了各自的连接池、共享 Schema、跨进程任务查询、并发取消和正常停机清理。

归档时删除了本轮人工验收遗留的独立 UUID Schema。独立复核显示本实验 Schema 和连接均为 0。此步只更新验收文档，测试结论沿用此前完整回归。

202 表示任务登记已提交，模拟任务仍由调用方显式触发。模拟执行中断可能留下 running 记录，当前实验没有自动恢复。并发写入期间 offset 分页可能随数据变化。Starlette `TestClient` 使用 httpx 时仍产生一条弃用警告，本轮保留已验收的依赖版本。
