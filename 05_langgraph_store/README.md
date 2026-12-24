# 第 7.3.7-2 步 · InMemoryStore 基础实验

使用 STM32 模拟诊断记忆验证 LangGraph Store 的读写、命名空间及跨线程共享。Python 3.13.12，LangGraph 1.2.25。版本满足同级主工程声明的 `langgraph>=1.2.25,<1.3`，本项目依赖清单固定为 `langgraph==1.2.25`。

| Namespace | Key | Value |
| --- | --- | --- |
| `("users", "user001", "preferences")` | `report_language` | `{"language": "中文"}` |
| `("users", "user001", "devices", "SIM-001")` | `temperature_anomaly` | `{"device_id": "SIM-001", "event": "曾出现温度异常"}` |

Namespace 是字符串元组。一个条目由 Namespace 和 Key 共同定位。用户范围来自模拟调用上下文，设备记忆也带用户前缀。

## 原生 API

```python
from langgraph.store.memory import InMemoryStore

store = InMemoryStore()
namespace = ("users", "user001", "preferences")
store.put(namespace, "report_language", {"language": "中文"})
item = store.get(namespace, "report_language")
print(item.value)
items = store.search(("users", "user001"))
store.delete(namespace, "report_language")
```

缺失的条目返回 `None`，搜索无匹配返回空列表。`search()` 按 Namespace 前缀匹配，例如用户前缀可查到该用户的偏好及设备记忆。不同用户和不同类别使用不同 Namespace，即使 Key 相同也能分别存储。

## 生命周期与隔离

- 同一 Store 实例可在多次图调用间复用。实际调用同一个编译后的 StateGraph，thread-A 写入中文偏好，thread-B 读取成功。
- 不同用户通过各自 Namespace 查询，另一用户的读取为空。Namespace 提供逻辑数据分区，直接持有 Store 的代码仍可指定任意 Namespace。实际项目应使用可信身份并限制访问范围。
- 新建 InMemoryStore 后，使用相同用户和 thread ID 也读不到旧实例数据。进程退出后内存数据消失，多个进程各自拥有内存实例。
- 图仅演示原生 Store 注入，未配置 checkpoint、向量索引或真实模型调用。

## 运行与验收

从工程根目录执行以下 PowerShell 命令。

```powershell
$env:LANGSMITH_TRACING = 'false'
$env:LANGCHAIN_TRACING_V2 = 'false'
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe .\05_langgraph_store\store_demo.py
.\.venv\Scripts\python.exe -m pytest .\05_langgraph_store\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

真实运行确认了写入、读取、前缀搜索、删除、用户和 Namespace 隔离、跨线程共享及新实例隔离。专项 6 项通过。参见 [LangGraph Store 与线程记忆](https://docs.langchain.com/oss/python/langgraph/persistence)。

## 第 7.3.7-3 步 · PostgresStore 基础持久化

[postgres_store_demo.py](postgres_store_demo.py) 用官方同步 PostgresStore 复用上述用户与设备 Namespace。实测 Python 3.13.12、LangGraph 1.2.25、langgraph-checkpoint-postgres 3.3.0、langgraph-checkpoint 4.4.2、Psycopg 3.3.10、psycopg-pool 3.3.4 和 PostgreSQL 17.12。新增直接依赖固定为 `langgraph-checkpoint-postgres==3.3.0`，满足主工程的 `>=3.3,<3.4` 范围。

PostgresStore 可以接收 psycopg 连接。连接设置 `autocommit=True`、`row_factory=dict_row`，由上下文管理器关闭。官方 `setup()` 在独立初始化阶段创建所需表和索引，日常读写只创建 Store 实例。默认 `index=None`，本轮实际只有 `store` 和 `store_migrations` 两张表。参见 [PostgresStore API](https://reference.langchain.com/python/langgraph.store.postgres/base/PostgresStore)。

### 初始化、运行与清理

使用现有本机 PostgreSQL 实验库。连接默认配置为 127.0.0.1:5432、agent_lab、agent_user，也可通过 PGHOST、PGPORT、PGDATABASE 和 PGUSER 覆盖。密码来自当前进程 PGPASSWORD。以下命令从工程根目录执行，输入已有数据库密码时隐藏字符。

```powershell
if (-not $env:PGPASSWORD) {
    $credential = [System.Net.NetworkCredential]::new('', (Read-Host 'PostgreSQL 密码' -AsSecureString))
    $env:PGPASSWORD = $credential.Password
}
$env:LANGGRAPH_STORE_SCHEMA = & .\.venv\Scripts\python.exe .\05_langgraph_store\postgres_store_demo.py init
if ($LASTEXITCODE -ne 0) { throw '初始化失败' }
.\.venv\Scripts\python.exe .\05_langgraph_store\postgres_store_demo.py demo
```

初始化生成独立的 `store_lab_<32位UUID>` Schema，连接的 search_path 指向该 Schema。重复执行 demo 可继续读写当前实验数据，关闭程序后记忆依然保存在 PostgreSQL。实验结束且确认无需保留本轮数据后，可执行以下命令清理当前 Schema。

```powershell
.\.venv\Scripts\python.exe .\05_langgraph_store\postgres_store_demo.py drop --schema $env:LANGGRAPH_STORE_SCHEMA
```

### 验收与隔离

| 验证场景 | 实测结果 |
| --- | --- |
| 基本读写及前缀搜索 | user001 的中文报告偏好与 SIM-001 的温度异常均成功写入并读取 |
| 固定 Key 更新和删除 | 第二个 Store 将 report_language 更新为英文，第一个 Store 立即读到新值，最终恢复中文。删除临时记录后读取为空 |
| 用户隔离 | user002 的 Namespace 搜索为空，同设备编号也无法通过自己的用户范围读到 user001 的记录 |
| 设备范围 | 不在模拟授权集合内的设备访问抛出 PermissionError，通过授权检查后才调用 Store |
| 生命周期 | 两个独立连接共享已提交数据。全部关闭后重新创建 Store 仍可读到原记忆 |
| 异常关闭 | 注入异常后连接已关闭，重新打开仍能读到之前已提交的数据 |

Namespace 实现逻辑隔离，应用层额外接收可信用户身份和允许访问的设备集合。这只是本节的模拟准入，真实认证授权需由调用方实施。关闭连接不会删除已提交记忆。本次验证的是数据库连接关闭与重新建立，未重启 PostgreSQL 服务。

### 自动化测试

`tests/test_postgres_store.py` 包含两个离线单元测试，以及六个显式启用的真实 PostgreSQL 测试。真实测试从独立 Schema 初始化，结束时各自清理并确认删除。

```powershell
$env:AGENT_LAB_PG_TEST = '1'
.\.venv\Scripts\python.exe -m pytest .\05_langgraph_store\tests -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

最终 14 项通过（原有 InMemoryStore 6 项、新增离线单元 2 项、真实 PostgreSQL 6 项），0 失败、0 跳过。`pip check` 通过，演示及测试创建的 Schema 已全部清理，独立查询未发现本轮连接残留。

## PostgresStore 多进程共享实验（7.3.7）

运行 ` .\.venv\Scripts\python.exe .\05_langgraph_store\multiprocess_demo.py`（沿用上述 PGPASSWORD 配置）。两个 spawn 进程分别建立 Store 和 PostgreSQL 连接，通过 Event 和 Barrier 协调写入及读取。不同 Key 并发写入、用户与设备 Namespace 隔离均得到验证；模拟进程异常退出后，已提交记录仍可读取。实验结束后核对连接关闭并清理独立 Schema。

本阶段实际验收为 16 项通过、0 失败、0 跳过，其中原有 14 项、新增多进程测试 2 项。Namespace 隔离仍依赖调用方的可信身份及授权检查。
