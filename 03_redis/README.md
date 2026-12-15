# Redis 本地连接实验

## Redis 阶段综合验收

2026-12-15 使用 Redis 8.12.2、redis-py 8.2.1、PostgreSQL 17.12 和项目 Python 3.13.12 完成整体验收。目录内 **40 项测试通过，0 失败，0 跳过**。连接池 4 项、数据类型 6 项、Cache-Aside 6 项、原子计数与 Lua 8 项、多 Worker 限流 4 项、限流与预算 5 项、锁 7 项。另实际运行连接演示核对 PING、SET、GET、EXPIRE、TTL、DEL。所有 Redis 测试连接真实服务，Cache-Aside 和联合预算测试也启用了真实 PostgreSQL。依赖检查通过。

```powershell
$env:AGENT_LAB_PG_TEST = "1"
# 使用当前进程已有的 PGPASSWORD。
.\.venv\Scripts\python.exe -X dev -m pytest .\03_redis\tests -q -rs -W error::ResourceWarning -W error::pytest.PytestUnraisableExceptionWarning -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

核验了连接复用和耗尽恢复、固定窗口截止时间、Worker 全局额度与进程退出，以及旧 Token 无法删除新锁。连接、连接池、数据类型、原子计数和锁的异步演示在各自返回后均无新增挂起任务。多进程测试通过退出码、连接名及实验 Schema 复核清理结果。最终独立扫描未发现实验键或遗留客户端连接，PostgreSQL Schema 和对象清单与测试前一致。

审查中复现了无效过期参数可能使 INCR 成功、EXPIRE 失败，进而留下无 TTL 的计数键。Lua 现于任何写入前验证窗口和限额为 1 至 2,147,483,647 的整数。新回归检查超范围窗口报错时不会创建计数键，限额无效时已有计数和截止时间保持原值。

阶段范围为单 Redis 实例上的学习验证。Cache-Aside 允许短时旧值，Redis 请求计数与 PostgreSQL 预算独立，固定窗口边界可能集中放行。锁过期后旧 Worker 仍可能执行，Token 校验只约束锁键释放。下一阶段建议通过 Redis Streams 学习消费组、ACK、待处理消息回收及消费幂等，并先用模拟工具验证异常重放。

第 5.7.2-1 步使用 Docker 中的独立 `agent-redis` 容器和 `redis.asyncio` 客户端。连接地址为 `redis://127.0.0.1:6379/0`，使用 Redis 的 0 号逻辑库。

从工程根目录运行。已创建容器时可以用 `docker start agent-redis` 启动。若本机尚未创建该容器，先检查 6379 端口可用，再执行创建命令。

```powershell
docker run --detach --name agent-redis --publish 127.0.0.1:6379:6379 --tmpfs /data redis:8.12.2-alpine
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe .\03_redis\connection_demo.py
```

Docker CLI 若未加入 PATH，可使用 Docker Desktop 的 `resources/bin/docker.exe`。容器仅发布到本机回环地址，`/data` 使用临时内存挂载。当前配置面向本地学习，适用于可重新生成的测试数据。

演示使用 `agent_lab:connection_test:` 前缀和随机后缀生成独立键。SET 时先设置 60 秒兜底过期，再用 EXPIRE 改为 30 秒并读取 TTL。DEL 后再次 GET 核对键已不存在。异常路径尝试删除本轮创建的键，并通过 `await client.aclose()` 释放客户端连接。

## 实测记录

2026-12-15 实测使用 Docker 29.10.1、Redis 8.12.2 和 redis-py 8.2.1。依赖已固定到 `requirements-dev.txt`。原项目 `.venv` 实际使用 Python 3.13.12，保留此环境并安装客户端。另用已安装的 Python 3.12.14 创建临时虚拟环境验证相同版本的客户端，两套环境均通过 `pip check`，临时环境已清理。

两次演示均得到 `PING=True`、`SET=True`、`GET=agent-lab`、`EXPIRE=True`、`TTL=30`、`DEL=1`。结束后客户端关闭，扫描未发现连接测试键。Redis 容器保留运行于 `127.0.0.1:6379`。

## 第 5.7.2-2 步 · 异步连接池与客户端生命周期

在真实 Redis 8.12.2 上使用 redis-py 8.2.1 和项目 Python 3.13.12 运行 [pool_demo.py](pool_demo.py)。从工程根目录执行以下命令，四项测试连接本机 Redis。

```powershell
.\.venv\Scripts\python.exe .\03_redis\pool_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests\test_pool.py -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

| 实验 | 本次实测 |
| --- | --- |
| 连接复用 | 在独立键上执行 SET 和 GET，三次 `CLIENT ID` 均为 17，测试键随后删除。 |
| 容量限制 | `max_connections=2` 时两个独占客户端同时持有连接。服务端 `CLIENT LIST` 只看到本池的 ID 18 和 19。 |
| 连接池耗尽 | 第三个请求立即抛出 `MaxConnectionsError`，本次约 0.077 ms。独立观察客户端仍返回 `PING=True`，确认限制来自本池。 |
| 释放与恢复 | 退出独占客户端上下文后，连接 18 被重新借出，后续 PING 成功。 |
| 生命周期 | 客户端自有池关闭后 ID 21 消失。两个客户端复用外部池的 ID 23，客户端关闭后连接仍在，调用 `pool.aclose()` 后消失。 |

连接 ID 和计时随运行变化。本实验使用普通 `ConnectionPool`，耗尽时直接报错。测试通过错误类型判断行为，未设置固定耗时阈值。

### 连接池由谁关闭

- `Redis.from_url(...)` 默认持有自己创建的异步池，调用 `await client.aclose()` 或退出异步上下文时同时关闭池。
- `Redis(connection_pool=pool)` 借用调用方提供的池。先关闭所有借用客户端，再由创建方调用一次 `await pool.aclose()`。
- 只有单个客户端使用外部创建的池时，也可以用 `Redis.from_pool(pool)` 将所有权交给客户端，由客户端关闭。参见 [redis-py 8.2.1 异步连接示例](https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html#connecting-and-disconnecting)。

### 多 Worker 容量

FastAPI 部署 4 个 Worker 时，每个 Worker 在自己的启动生命周期内创建独立连接池，设置 `max_connections=10`，关闭 Worker 时释放该池。应用池的总连接上限约为 **4 × 10 = 40**。连接按需创建，常驻数量随负载变化。Worker 之间避免继承或共享已经建立的连接池。

Redis `maxclients` 需要覆盖所有客户端，包括应用池、监控、管理工具、其他服务以及部署替换期间的重叠连接。本机只读查询实测为 10000。

新增专项 **4 项通过**，`pip check` 通过。演示及测试结束后，从独立观察连接核对，测试键扫描为空，Redis 仅剩正在进行检查的连接，该连接在检查结束后关闭。

## 第 5.7.3-2 步 · Redis 五种数据类型

[异步演示](data_types_demo.py)使用本机 Redis 8.12.2、redis-py 8.2.1 和 Python 3.13.12，开启 `decode_responses=True`。场景数据为 STM32 诊断示例。

| 类型 | 命令 | 实测结果及用途 |
| --- | --- | --- |
| String | SET、GET、INCR、DECR、EXISTS、DEL | T001 状态为 `running`，访问计数 0 → 1 → 2 → 1。删除状态和计数两个键后，EXISTS 返回 0。 |
| Hash | HSET、HGET、HGETALL、HDEL、HEXISTS | T001 温度从 `38.5` 更新为 `41.2`，其余字段保持原值。单独删除 firmware 后，HEXISTS 返回 False。 |
| List | LPUSH、RPUSH、LPOP、RPOP、LRANGE、LLEN | 诊断任务依次为 T001、T002、T003。左侧取出 T001，右侧取出 T003，剩下 T002。用于演示两端操作。 |
| Set | SADD、SREM、SISMEMBER、SMEMBERS、SCARD | 已处理集合加入 T001、T002 后重复添加 T001，新增数为 0，成员数仍为 2。移除 T001 后仅剩 T002。 |
| Sorted Set | ZADD、ZRANGE、ZSCORE、ZRANK、ZREM | 任务优先级升序为 T001(10)、T003(20)、T002(30)，降序为 T002、T003、T001。T002 的分数为 30、升序排名为 2（从 0 开始），移除后最高优先级为 T003。 |

每个实验登记本轮 `agent_lab:data_types:<UUID>:` 下的完整键名。正常退出或测试异常时，均通过 `try/finally` 删除登记的键并关闭客户端。异常清理测试还验证另一个 UUID 下的键保留原值。List 示例只涵盖基本队列操作，消费确认和失败重试超出本实验范围。

```powershell
.\.venv\Scripts\python.exe .\03_redis\data_types_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests -q -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

新增 6 项真实 Redis 测试，与原有 4 项连接池测试共 **10 项通过**。`pip check` 通过。执行结束后，独立观察客户端确认测试键扫描为空，未发现遗留实验连接。

## 第 5.7.4-2 步 · TTL 与 Cache-Aside

[固件版本示例](cache_demo.py)使用 Redis 8.12.2 和 PostgreSQL 17.12。PostgreSQL 保存设备 T001 的当前固件版本，Redis 保存以实验 Schema 和设备 ID 区分的缓存。实验表 `device_firmware` 独立建在本轮 UUID Schema 内。

- **读路径**先查 Redis。命中直接返回。未命中通过独立 AsyncSession 查库，退出 Session 后写入缓存并一次设置 60 秒 TTL。查不到设备时返回 `None`，缺失结果不缓存。
- **写路径**在独立 AsyncSession 中更新 PostgreSQL。事务提交完成后才执行 Redis DEL。数据库更新失败时保留缓存。
- **过期验证**将实验键的 TTL 缩为 1 秒，限时轮询等待键消失，再通过 SQLAlchemy 执行事件核对实际 SELECT 次数。

在工程根目录沿用本机 `PGPASSWORD`，再运行以下命令。

```powershell
.\.venv\Scripts\python.exe .\03_redis\cache_demo.py
$env:AGENT_LAB_PG_TEST = "1"
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

| 步骤 | 实测结果 | 累计 SELECT |
| --- | --- | --- |
| 首次读取 | 未命中，返回 1.0.0，TTL 为 60 秒 | 1 |
| 第二次读取 | 命中，返回 1.0.0 | 1 |
| 缩短 TTL 并过期 | 回源返回 1.0.0，重新设置 60 秒 TTL | 2 |
| 更新并提交 | 数据库版本为 2.0.0，旧缓存键删除 | 2 |
| 失效后读取 | 回源返回 2.0.0，并重建缓存 | 3 |

六项新增集成测试中，提交顺序测试在 Redis DEL 执行前借独立 Session 读到新版本。失败测试使用真实 PostgreSQL CHECK 违规（SQLSTATE `23514`），核对数据库及缓存均仍为 1.0.0。连同此前 10 项 Redis 测试，累计 **16 项通过，0 跳过**。最终演示及专项测试的 7 个 Schema、缓存键、客户端连接及引擎池均已清理，`pip check` 通过。

PostgreSQL 提交和 Redis 删除分别执行。提交成功后如果删除失败，调用方会收到 Redis 异常，数据库仍保存新版本，旧缓存可能保留到 TTL 到期。并发未命中可能同时回源，读写交错时也可能把旧版本回填到缓存。60 秒 TTL 限制单条旧缓存的存活时间，故障恢复、并发回填协调与强一致性超出本实验范围。

## 第 5.7.5-2 步 · 原子计数与 Lua 固定窗口限流

[异步演示](atomic_demo.py)在 Redis 8.12.2 上模拟诊断请求计数与按用户限流。使用 redis-py 8.2.1 和当前项目 Python 3.13.12。

- **INCR 原子计数**由 Redis 作为单条命令完成读、加一和写回。100 个协程共享一个计数键，每个返回值恰好覆盖 1 至 100，最终计数为 100。参见 [Redis INCR 文档](https://redis.io/docs/latest/commands/incr/)。
- **Lua 原子执行**把检查键是否已存在、INCR、首次 EXPIRE 和读取 TTL 放进同一个 EVAL。限流脚本在同一次执行中判断是否允许。Redis 执行脚本期间不会穿插其他客户端命令。`KEYS[1]` 传入用户对应的键，`ARGV[1]` 和 `ARGV[2]` 分别传入窗口秒数和限额。参见 [Redis Lua 脚本机制](https://redis.io/docs/latest/develop/programmability/eval-intro/)。
- **固定窗口**从该用户的首个请求开始，默认持续 60 秒。计数不超过 20 时允许。拒绝的请求也计入本窗口，后续请求不续期。键到期后，下个请求从 1 开始新窗口。

| 验证项 | 实测结果 |
| --- | --- |
| Lua 首次与后续计数 | 首次返回计数 1、TTL 60 秒。演示将该键的剩余期限缩短至 5 秒，第二次返回计数 2、TTL 5 秒，`PEXPIRETIME` 完全一致。 |
| 顺序限流 | 前 20 次允许，第 21 次拒绝，剩余 TTL 为 60 秒。 |
| 并发限流 | 同一用户 50 个协程竞争，20 个允许、30 个拒绝。Redis 计数为 50，另一用户的首个请求计数为 1 并获准。 |
| 实际过期 | 独立 1 秒窗口到期后 TTL 返回 `-2`，下一次请求获准并重新计数为 1。 |

```powershell
.\.venv\Scripts\python.exe .\03_redis\atomic_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests\test_atomic.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

新增 7 项真实 Redis 测试全部通过，另有 10 项连接池与数据类型回归通过。`pip check` 通过。每轮使用 `agent_lab:atomic:<UUID>:` 下登记的完整键名。正常退出和异常路径都删除这些键并关闭异步客户端，最终独立扫描未发现残留测试键或连接。

Lua 的原子性保证执行过程不被穿插，脚本发生错误时，已执行的写操作不会回滚。脚本执行会占用 Redis 执行线程，示例只包含短小操作。固定窗口边界前后可能各放行一批请求，结果未知时重试也可能重复计数。实验的用户键仅用于模拟身份分组。

## 第 5.7.5-3 步 · 多 Worker 固定窗口限流

[多进程演示](multi_worker_demo.py)使用 Windows 兼容的 `spawn` 启动 4 个独立进程。每个子进程启动后通过 `Redis.from_url()` 创建自身异步客户端和最多 1 条连接的池，取得 Redis `CLIENT ID` 后到达 Barrier。全部到齐后，每个 Worker 用前一步的 `check_limit()` 对 `user001` 发起 25 次请求。子进程通过管道回传本地结果，限流计数全部由 Redis 维护。

```powershell
.\.venv\Scripts\python.exe .\03_redis\multi_worker_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests\test_multi_worker.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
```

| 核验项 | 本次实测 |
| --- | --- |
| Worker 与独立连接 | 4 个不同 PID，Redis CLIENT ID 为 417、418、419、420，全部正常退出。 |
| `user001` 全局额度 | 合计 100 个请求，允许 20、拒绝 80。计数响应完整覆盖 1 至 100，最终值为 100，TTL 为 60 秒。 |
| `user002` 独立窗口 | `user001` 达到限额后，`user002` 前 20 个请求仍全部获准，第 21 个被拒绝。验证期间 `user001` 计数保持 100。 |
| 异常退出 | 一个 Worker 在完成首次请求后注入异常，退出码为 1，其余 3 个正常退出。Redis 保留 76 次已执行请求，清理后无遗留进程、连接或键。 |

主进程对 Barrier、结果收集和子进程退出设置等待上限，超时路径终止并回收本轮子进程。Worker 通过 `finally` 关闭自有客户端及池。主进程随后通过独立连接核对本轮客户端名已消失，并按完整键名删除 UUID 命名空间内的两个用户键。

实测 4 项多 Worker 专项及 17 项原子操作、连接池和数据类型回归，共 **21 项通过，0 失败，0 跳过**。`pip check` 通过。全局额度由同一个 Redis 键约束，每个 Worker 获准多少次取决于请求到达顺序。窗口仍由首个请求开启，同一窗口内的拒绝请求也计数，后续请求不会续期。

## 第 5.7.5-4 步 · Redis 限流与 PostgreSQL 工具预算

[综合演示](integrated_limit_budget_demo.py)沿用前一步的 spawn、Barrier、管道和进程清理逻辑。4 个 Worker 各创建自己的 Redis 客户端及 AsyncEngine，各处理 25 个 `user001` 请求。每次放行才调用已有 `ToolExecutionService.reserve()`，由同一个数据库事务领取审批、原子扣减 T001 预算并写入工具预留。Redis 操作位于 PostgreSQL 事务之外。

Redis 使用 60 秒窗口，前 20 次可进入数据库。按 Redis 返回的全局计数，为这 20 个请求分配预置审批 `A-001` 至 `A-020`。工具调用编号由 Worker 编号和请求序号组成。实验在复用 ORM 模型的独立 UUID Schema 中将任务预算设为 7。

从工程根目录使用本机 `PGPASSWORD` 运行：

```powershell
.\.venv\Scripts\python.exe .\03_redis\integrated_limit_budget_demo.py
$env:AGENT_LAB_PG_TEST = "1"
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

| Worker | Redis 拒绝 | PG 预留成功 | PG 预算不足 |
| --- | ---: | ---: | ---: |
| 0 | 19 | 3 | 3 |
| 1 | 20 | 1 | 4 |
| 2 | 20 | 2 | 3 |
| 3 | 21 | 1 | 3 |
| **合计** | **80** | **7** | **13** |

各 Worker 的分布随调度变化。Redis 最终计数 100、TTL 60 秒。80 个拒绝请求的 SQL 执行数和连接借出数均为 0。PostgreSQL 最终预算 0，新增 7 条 `reserved`。7 条审批为 `executing`，其他 13 条回滚为 `approved`。

异常测试让 4 个 Worker 在真实 INSERT flush 后、提交前失败。预算仍为 7，20 条审批均为 `approved`，工具记录为 0，Redis 仍保留 4 次请求计数。正常和异常两轮均清理了进程、Redis 键及连接、PostgreSQL 连接和实验 Schema。新增 5 项真实集成测试，Redis 套件共 **32 项通过，0 失败，0 跳过**。`pip check` 通过。

Redis 计数与 PostgreSQL 预算是两个独立限制。预算不足或数据库异常时，已经计入 Redis 的请求次数按实验规则保留。限流与预留之间没有跨库提交保证，提交结果未知后的恢复仍需单独处理。本实验的工具预留终止于数据库记录。

## 第 5.7.6-2 步 · 诊断任务锁

[锁演示](lock_demo.py)复用本机 Redis 地址。每个持有者使用独立 `RedisLock` 实例。获取时生成 UUID Token，通过 `SET lock:diagnosis:{task_id} token NX PX ttl_ms` 一次完成条件写入和毫秒级过期设置。`acquire()` 返回布尔值。释放时 Lua 原子比较键值和本地 Token，匹配才执行 DEL 返回 1，键不存在或 Token 不匹配时返回 0。参见 [Redis 单实例锁实现](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/#correct-implementation-with-a-single-instance)。

```powershell
.\.venv\Scripts\python.exe .\03_redis\lock_demo.py
.\.venv\Scripts\python.exe -m pytest .\03_redis\tests\test_lock.py -q -rs -p no:cacheprovider --basetemp ".pytest-user-tmp/$([guid]::NewGuid())"
.\.venv\Scripts\python.exe -m pip check
```

| 实验 | Redis 8.12.2 实测结果 |
| --- | --- |
| 基本操作 | A 获取成功，B 被拒绝，A 释放返回 1，B 随后获取并释放成功。 |
| 并发争抢 | `asyncio.gather` 发起 10 次竞争，1 次成功、9 次失败。成功者释放后，另一协程可以重新获取。 |
| 安全释放 | A 的租约过期后 B 获得新 Token。A 尝试释放返回 0，Redis 中仍是 B 的 Token。B 释放返回 1。 |
| 过期恢复 | 设置 500 ms，首次读取剩余 499 ms。轮询观测 PTTL 返回 -2 后，B 重新获取成功。 |
| 持锁异常 | 注入的诊断异常传播到调用方，`finally` 释放锁，后续 Worker 可以获取。 |

实验任务 ID 下带有 UUID，仅由对应持有者通过 Lua 释放本轮锁。7 项新增专项和 21 项仅依赖 Redis 的回归共 **28 项通过，0 失败，0 跳过**。`pip check` 通过。独立检查未发现残留实验锁键或客户端连接。

**TTL 到期后，旧 Worker 可能仍在执行。** Redis 过期只使后续 Worker 可以获取租约，无法停止旧协程，也无法单独保证外部设备操作的安全。当前实现使用单 Redis 实例和固定时长租约，自动续期、Fencing Token 与故障切换属于独立机制。PostgreSQL 原子预算扣减和唯一约束仍负责数据库的一致性。
