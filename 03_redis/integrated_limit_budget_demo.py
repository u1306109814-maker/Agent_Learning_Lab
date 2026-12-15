"""四进程联合验证 Redis 请求限流与 PostgreSQL 工具预算。"""

import asyncio
import multiprocessing as mp
import os
import sys
from collections import Counter
from importlib import import_module
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

if __package__:
    from .atomic_demo import REQUEST_LIMIT, check_limit
    from .connection_demo import REDIS_URL
    from .multi_worker_demo import CLIENT_OPTIONS, REQUESTS_PER_WORKER, WORKERS, WorkerRoundError, run_workers
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from atomic_demo import REQUEST_LIMIT, check_limit
    from connection_demo import REDIS_URL
    from multi_worker_demo import CLIENT_OPTIONS, REQUESTS_PER_WORKER, WORKERS, WorkerRoundError, run_workers

orm = import_module("03_sqlalchemy.orm_model_demo")
services = import_module("03_sqlalchemy.services")
repos = import_module("03_sqlalchemy.repositories")

TASK_ID = "T001"
BUDGET = 7
KEY_PREFIX = "agent_lab:integrated_budget:"


def approval_id(redis_count: int) -> str:
    return f"A-{redis_count:03d}"


class InjectedFailure(RuntimeError):
    """在真实 INSERT 已执行、事务尚未提交时模拟异常。"""


class FailingToolCalls(repos.ToolCallRepository):
    async def create_reserved(self, session, task_id, tool_call_id, tool_args):
        await super().create_reserved(session, task_id, tool_call_id, tool_args)
        await session.flush()
        raise InjectedFailure("工具预留已 flush，提交前注入异常")


async def handle_request(redis, service, key, call_id, activity):
    before = activity.copy()
    decision = await check_limit(redis, key)
    approval = approval_id(decision.count)
    result = {
        "count": decision.count, "approval_id": approval, "call_id": call_id, "remaining": None,
        "record_id": None,
    }
    if not decision.allowed:
        result["outcome"] = "rate_limited"
    else:
        try:
            reserved = await service.reserve(TASK_ID, approval, call_id, {"limit_count": decision.count})
        except services.NoBudget:
            result["outcome"] = "no_budget"
        except InjectedFailure:
            result["outcome"] = "injected_failure"
        else:
            result.update(outcome="reserved", remaining=reserved["remaining_budget"], record_id=reserved["record_id"])
    result["sql"] = activity["sql"] - before["sql"]
    result["checkouts"] = activity["checkouts"] - before["checkouts"]
    return result


def pg_worker_name(schema, index):
    return f"{schema}_{index}"


async def run_worker(index, barrier, key, client_name, url, schema, inject_failure):
    report = {"worker": index, "pid": os.getpid(), "client_id": None, "requests": [], "error": None}
    engine = create_async_engine(
        url, isolation_level="READ COMMITTED", pool_size=1, max_overflow=0,
        connect_args={"connect_timeout": 5, "application_name": pg_worker_name(schema, index)},
        execution_options={"schema_translate_map": {None: schema}},
    )
    pool = engine.pool
    activity = Counter()

    def count_sql(conn, cursor, statement, parameters, context, executemany):
        activity["sql"] += 1

    def count_checkout(dbapi_connection, connection_record, connection_proxy):
        activity["checkouts"] += 1

    try:
        event.listen(engine.sync_engine, "before_cursor_execute", count_sql)
        event.listen(pool, "checkout", count_checkout)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        service = services.ToolExecutionService(factory, calls=FailingToolCalls() if inject_failure else None)
        async with Redis.from_url(REDIS_URL, max_connections=1, client_name=client_name, **CLIENT_OPTIONS) as redis:
            report["client_id"] = await redis.client_id()
            barrier.wait(timeout=12)
            for sequence in range(REQUESTS_PER_WORKER):
                result = await handle_request(redis, service, key, f"W{index}-{sequence:02d}", activity)
                report["requests"].append(result)
                if result["outcome"] == "injected_failure":
                    report["error"] = "工具预留已 flush，提交前注入异常"
                    break
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        borrowed = pool.checkedout()
        await engine.dispose()
        report["pg_pool"] = (borrowed, pool.checkedout(), pool.checkedin())
    return report


def worker_entry(index, barrier, key, client_name, sender, _unused, url, schema, inject_failure):
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with sender:
        report = asyncio.run(
            run_worker(index, barrier, key, client_name, url, schema, inject_failure),
            loop_factory=loop_factory,
        )
        sender.send(report)
    if report["error"] is not None:
        raise SystemExit(1)


def seed(engine):
    with Session(engine) as session, session.begin():
        task = orm.DiagnosisTask(task_id=TASK_ID, status="running", remaining_budget=BUDGET)
        task.approval_records = [
            orm.ApprovalRecord(approval_id=approval_id(count), status="approved")
            for count in range(1, REQUEST_LIMIT + 1)
        ]
        session.add(orm.User(user_id="U001", username="综合限流实验", tasks=[task]))


def database_snapshot(engine):
    with Session(engine) as session:
        task = session.get(orm.DiagnosisTask, TASK_ID)
        approvals = dict(session.execute(select(orm.ApprovalRecord.approval_id, orm.ApprovalRecord.status)).all())
        tools = {
            call.tool_call_id: (call.id, call.status)
            for call in session.scalars(select(orm.ToolCall))
        }
        return {"remaining": task.remaining_budget, "approvals": approvals, "tools": tools}


def verify_pg_workers_closed(engine, schema):
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND application_name = ANY(:worker_names)"
    )
    names = [pg_worker_name(schema, index) for index in range(WORKERS)]
    deadline = monotonic() + 3
    # 每轮结束事务，防止 PostgreSQL 统计快照掩盖实际断开。
    while True:
        with engine.connect() as conn:
            if conn.scalar(query, {"worker_names": names}) == 0:
                return 0
        if monotonic() >= deadline:
            raise RuntimeError("本轮 PostgreSQL Worker 连接仍存在")
        sleep(0.025)


async def finish_redis(key, client_name):
    async with Redis.from_url(REDIS_URL, **CLIENT_OPTIONS) as observer:
        try:
            async with asyncio.timeout(3):
                while any(row["name"] == client_name for row in await observer.client_list()):
                    await asyncio.sleep(0.025)
            value = await observer.get(key)
            ttl = await observer.ttl(key)
        finally:
            await observer.delete(key)
            if await observer.exists(key):
                raise AssertionError("本轮限流键尚未清理")
    return {"count": int(value) if value is not None else 0, "ttl": ttl, "connections": 0, "keys": 0}


def run_experiment(password: str, *, inject_failure: bool = False):
    run_id = uuid4().hex
    key = f"{KEY_PREFIX}{run_id}:user001"
    client_name = f"agent_lab_budget_{run_id}"
    schema = None
    try:
        with orm.experiment_schema(password) as (engine, schema):
            seed(engine)
            try:
                workers = run_workers(
                    key, client_name, target=worker_entry, worker_args=(engine.url, schema, inject_failure),
                )
                database = database_snapshot(engine)
            finally:
                try:
                    pg_connections = verify_pg_workers_closed(engine, schema)
                finally:
                    redis = asyncio.run(finish_redis(key, client_name))
    finally:
        if schema is not None:
            orm.verify_schema_removed(password, schema)

    requests = [result for worker in workers for result in worker["requests"]]
    report = {
        "workers": workers, "requests": requests, "outcomes": dict(Counter(r["outcome"] for r in requests)),
        "database": database, "redis": redis, "pg_connections": pg_connections, "schema_removed": schema,
    }
    if any(worker["error"] is not None or worker["exitcode"] != 0 for worker in workers):
        raise WorkerRoundError(report)
    return report


def main():
    report = run_experiment(orm.connection_demo.read_password())
    for worker in report["workers"]:
        print("Worker", worker["worker"], "PID", worker["pid"], "Redis CLIENT ID", worker["client_id"],
              "结果", dict(Counter(row["outcome"] for row in worker["requests"])),
              "PG 池", worker["pg_pool"], "退出码", worker["exitcode"])
    outcomes, database, redis = report["outcomes"], report["database"], report["redis"]
    assert outcomes == {"rate_limited": 80, "reserved": 7, "no_budget": 13}
    assert redis["count"] == 100 and 0 < redis["ttl"] <= 60
    assert database["remaining"] == 0 and len(database["tools"]) == 7
    assert Counter(database["approvals"].values()) == {"executing": 7, "approved": 13}
    assert all(row["sql"] == row["checkouts"] == 0 for row in report["requests"]
               if row["outcome"] == "rate_limited")
    print("Redis 放行", outcomes["reserved"] + outcomes["no_budget"], "拒绝", outcomes["rate_limited"],
          "最终计数", redis["count"], "TTL", redis["ttl"])
    print("PG 预留成功", outcomes["reserved"], "预算不足", outcomes["no_budget"],
          "最终预算", database["remaining"], "预留记录", len(database["tools"]))
    print("审批", dict(Counter(database["approvals"].values())), "80 个限流拒绝请求的 SQL 和连接借出均为 0")
    print("清理", "Redis 连接", redis["connections"], "Redis 键", redis["keys"],
          "PG 连接", report["pg_connections"], "已删除 Schema", report["schema_removed"])


if __name__ == "__main__":
    mp.freeze_support()
    main()
