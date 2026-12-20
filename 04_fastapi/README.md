# 第 6.2.7 节 · 最小 FastAPI 诊断服务

使用内存中的 STM32 模拟诊断任务练习路由、参数校验、响应模型、异常映射和接口测试。FastAPI 定义应用和接口，Uvicorn 在本机接收 HTTP 请求。ASGI 是服务器与应用之间传递请求和响应的接口规范。

| 模块 | 职责 |
|---|---|
| `diagnosis_api/main.py` | 创建应用和独立任务状态，注册路由与异常处理器 |
| `diagnosis_api/routes.py` | 定义健康检查和诊断路由，声明接口参数、状态码及文档 |
| `diagnosis_api/schemas.py` | 定义 Pydantic 请求、公开响应与错误模型 |
| `diagnosis_api/service.py` | 管理内存任务、筛选、分页和取消规则 |
| `diagnosis_api/domain_errors.py`、`exceptions.py` | 定义独立业务异常并映射为 HTTP 错误 |
| `tests/test_api.py` | 每个测试创建独立应用，通过 TestClient 验证接口 |

## 启动

从工程根目录运行以下 PowerShell 命令。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn diagnosis_api.main:app --app-dir .\04_fastapi --host 127.0.0.1 --port 8000
```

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

202 只表示模拟记录已登记，`timeout` 和 `enable_mcp` 仅保留为请求记录中的数据。内存任务在进程重启后丢失，多个 Worker 各自持有任务状态，本实验默认使用单 Worker。

## 第 6.2.7 节验收

使用 Python 3.13、FastAPI 0.168.3、Uvicorn 0.58.0、Pydantic 2.14.4、httpx 0.29.0 和 pytest 9.2.0 完成验收。已有结果为 **210 项通过，0 失败，0 跳过**，其中 FastAPI 接口测试 17 项，原有实验回归 193 项。真实 Uvicorn 启动、健康检查、任务登记和文档路由均已验证，Swagger UI 人工验收通过。

接口测试通过时有一条 `StarletteDeprecationWarning`。当前 Starlette 的 `TestClient` 已弃用 httpx 后端，并提示迁移至 httpx2。本节按现有依赖约定保留 httpx，后续升级测试客户端时需重新验证兼容性。
