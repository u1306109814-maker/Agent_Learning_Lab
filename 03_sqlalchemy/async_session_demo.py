"""同步管理临时 Schema，在单一事件循环内验证 SQLAlchemy 异步访问。"""

import asyncio
import json
import sys
from contextlib import contextmanager
from importlib import import_module

import psycopg
from sqlalchemy import event, inspect, select, text, update
from sqlalchemy.exc import MissingGreenlet
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.exc import DetachedInstanceError

if __package__:
    orm = import_module(f"{__package__}.orm_model_demo")
else:
    import orm_model_demo as orm

Task, ToolCall = orm.DiagnosisTask, orm.ToolCall
BUDGET = select(Task.remaining_budget).where(Task.task_id == "T001")


@contextmanager
def trace_sql(engine):
    """只记录当前异步 Engine 的成功 SQL，不保存参数。"""
    target = engine.sync_engine
    verbs = []

    def record(conn, cursor, statement, parameters, context, executemany):
        verbs.append(statement.split(None, 1)[0].upper())

    event.listen(target, "after_cursor_execute", record)
    try:
        yield verbs
    finally:
        event.remove(target, "after_cursor_execute", record)
        if event.contains(target, "after_cursor_execute", record):
            raise AssertionError("SQL 事件监听器未解除")


async def seed(factory):
    """每组实验独立提交相同的任务及其关联记录。"""
    async with factory.begin() as session:
        task = Task(task_id="T001", status="running", remaining_budget=5)
        task.tool_calls.append(ToolCall(id="C001", tool_call_id="read", tool_args={}))
        task.approval_records.append(orm.ApprovalRecord(approval_id="A001", status="approved"))
        session.add(orm.User(user_id="U001", username="实验用户", tasks=[task]))


async def connections(factory, engine):
    """顺序借用两次，用后端 PID 和驱动对象确认物理连接复用。"""
    async with factory() as first:
        probe = (await first.execute(text(
            "SELECT 1, current_database(), pg_backend_pid()"
        ))).one()
        connection = await first.connection()
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
    returned = engine.pool.checkedout()

    async with factory() as second:
        task = await second.get(Task, "T001")
        pid = await second.scalar(text("SELECT pg_backend_pid()"))
        raw = await (await second.connection()).get_raw_connection()
        reused = raw.driver_connection is driver
    return {
        "probe": tuple(probe), "pid": pid, "reused": reused,
        "psycopg_async": isinstance(driver, psycopg.AsyncConnection),
        "task": (task.task_id, task.remaining_budget),
        "checked_out": (returned, engine.pool.checkedout()),
    }


async def crud(factory, engine):
    """每次提交后使用新的 Session 读取 T002。"""
    with trace_sql(engine) as sql:
        async with factory.begin() as session:
            session.add(Task(task_id="T002", user_id="U001", status="pending"))
        async with factory() as reader:
            created = await reader.get(Task, "T002")
            rows = await reader.scalars(select(Task).where(Task.status == "pending"))
            pending = [task.task_id for task in rows.all()]

        async with factory() as session:
            task = await session.get(Task, "T002")
            task.status = "completed"
            await session.commit()
        async with factory() as reader:
            updated = await reader.get(Task, "T002")

        async with factory.begin() as session:
            await session.delete(await session.get(Task, "T002"))
        async with factory() as reader:
            deleted = await reader.get(Task, "T002")
            original = await reader.get(Task, "T001")
    return {
        "created": (created.task_id, created.status, created.remaining_budget),
        "pending": pending, "updated": updated.status, "deleted": deleted is None,
        "original": original.status, "writes": [op for op in sql if op != "SELECT"],
    }


class ReservationRejected(Exception):
    """预算不足、任务状态不符或实验主动拒绝预留。"""


async def reserve(session, call_id, *, reject=False):
    """只执行同一事务内的业务操作，提交或回滚由外层负责。"""
    statement = (
        update(Task)
        .where(Task.task_id == "T001", Task.status == "running", Task.remaining_budget > 0)
        .values(remaining_budget=Task.remaining_budget - 1)
        .returning(Task.remaining_budget)
    )
    remaining = await session.scalar(statement)
    if remaining is None:
        raise ReservationRejected("任务不可预留")
    if reject:
        # RETURNING 已取得 PostgreSQL 实际扣减后的预算，尚未创建工具记录。
        raise ReservationRejected("登记前拒绝", remaining)
    session.add(ToolCall(id=call_id, task_id="T001", tool_call_id=call_id,
                         status="reserved", tool_args={}))
    return remaining


async def snapshot(factory):
    """独立事务读取标量和全部工具编号，防止只核对内存中的对象。"""
    async with factory() as reader:
        budget = await reader.scalar(BUDGET)
        calls = await reader.execute(
            select(ToolCall.tool_call_id, ToolCall.status)
            .where(ToolCall.task_id == "T001").order_by(ToolCall.tool_call_id)
        )
        return budget, [tuple(row) for row in calls]


async def transactions(factory, engine):
    result = {}
    async with factory() as session:
        task = await session.get(Task, "T001")
        task.remaining_budget = 4
        await session.flush()
        result["inside"] = await session.scalar(BUDGET)
    result["close"] = await snapshot(factory)

    async with factory.begin() as session:
        task = await session.get(Task, "T001")
        task.remaining_budget = 4
    result["commit"] = await snapshot(factory)

    # 异常必须离开 begin 上下文，才能驱动自动回滚。
    with trace_sql(engine) as failed:
        try:
            async with factory.begin() as session:
                await reserve(session, "rejected", reject=True)
        except ReservationRejected as error:
            result["rejection"] = error.args
        else:
            raise AssertionError("预期拒绝未发生")
    result["rollback"] = await snapshot(factory)
    with trace_sql(engine) as success:
        async with factory.begin() as session:
            result["remaining"] = await reserve(session, "inspect")
    result["reserved"] = await snapshot(factory)
    result["writes"] = (failed, success)
    return result


async def implicit_io(factory, engine):
    """各场景的预期异常从独立的 Session 上下文传播出来。"""
    result = {}
    try:
        async with factory() as session:
            task = await session.get(Task, "T001")
            result["lazy_before"] = (inspect(task).persistent, "tool_calls" in inspect(task).unloaded)
            _ = task.tool_calls
    except MissingGreenlet as error:
        result["lazy_error"] = type(error)
    else:
        raise AssertionError("未加载关系没有触发 MissingGreenlet")

    try:
        async with factory(expire_on_commit=True) as session:
            task = await session.get(Task, "T001")
            await session.commit()
            state = inspect(task)
            result["expired_before"] = (state.persistent, "remaining_budget" in state.expired_attributes)
            _ = task.remaining_budget
    except MissingGreenlet as error:
        result["expired_error"] = type(error)
    else:
        raise AssertionError("过期属性没有触发 MissingGreenlet")

    async with factory() as session:
        task = await session.get(Task, "T001")
        await session.commit()
        with trace_sql(engine) as sql:
            result["loaded"] = ("remaining_budget" not in inspect(task).unloaded, task.remaining_budget, sql)

    async with factory() as session:
        task = await session.get(Task, "T001")
    state = inspect(task)
    result["detached_before"] = (state.detached, "tool_calls" in state.unloaded)
    try:
        _ = task.tool_calls
    except DetachedInstanceError as error:
        result["detached_error"] = type(error)
    else:
        raise AssertionError("脱离对象意外加载了关系")
    return result


def detail_query(task_id):
    return select(Task).where(Task.task_id == task_id).options(selectinload(Task.tool_calls))


async def loading(factory, engine):
    """对照预加载与按需刷新，并从独立写事务读取新的预算。"""
    async with factory() as session:
        with trace_sql(engine) as eager:
            tasks = await session.scalars(detail_query("T001"))
        task = tasks.one()
        eager_loaded = "tool_calls" not in inspect(task).unloaded
        with trace_sql(engine) as access:
            ids = [call.tool_call_id for call in task.tool_calls]

    async with factory() as session:
        task = await session.get(Task, "T001")
        unloaded = "tool_calls" in inspect(task).unloaded
        with trace_sql(engine) as refresh:
            await session.refresh(task, ["tool_calls"])
        loaded = "tool_calls" not in inspect(task).unloaded
        with trace_sql(engine) as access_again:
            refreshed_ids = [call.tool_call_id for call in task.tool_calls]

        async with factory.begin() as writer:
            other = await writer.get(Task, "T001")
            other.remaining_budget = 3
        old = task.remaining_budget
        with trace_sql(engine) as scalar:
            await session.refresh(task, ["remaining_budget"])
        return {
            "eager": (eager_loaded, ids, eager, access),
            "refresh": (unloaded, loaded, refreshed_ids, refresh, access_again),
            "scalar": (old, task.remaining_budget, scalar),
        }


async def get_task_detail(factory, task_id: str) -> dict | None:
    """在连接关闭前构造普通数据，不将 ORM 对象交给调用方。"""
    async with factory() as session:
        task = (await session.scalars(detail_query(task_id))).one_or_none()
        if task is None:
            return None
        return {
            "task_id": task.task_id,
            "status": task.status,
            "remaining_budget": task.remaining_budget,
            "tool_calls": [
                {"tool_call_id": call.tool_call_id, "status": call.status}
                for call in task.tool_calls
            ],
        }


async def export_detail(factory, engine):
    with trace_sql(engine) as query:
        data = await get_task_detail(factory, "T001")
    returned = engine.pool.checkedout()
    with trace_sql(engine) as outside:
        encoded = json.dumps(data, ensure_ascii=False)
    missing = await get_task_detail(factory, "missing")
    return data, encoded, missing, returned, query, outside


async def run_async(url, schema, experiment):
    """池和驱动连接只属于本次事件循环。检查释放前保存的原池。"""
    engine = create_async_engine(
        url, isolation_level="READ COMMITTED",
        connect_args={"connect_timeout": 5, "application_name": schema},
        execution_options={"schema_translate_map": {None: schema}},
    )
    pool = engine.pool
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        await seed(factory)
        result = await experiment(factory, engine)
    finally:
        borrowed = pool.checkedout()
        await engine.dispose()
        resources = (borrowed, pool.checkedout(), pool.checkedin())
        if resources != (0, 0, 0):
            raise AssertionError(f"连接未释放：{resources}")
    return result, resources


def run_experiment(password, experiment):
    """在 asyncio.run 外复用已有同步建表和清理逻辑，仅向异步端传 URL 与 Schema。"""
    # Windows 下 Psycopg 异步连接使用 Selector，避免改变进程的全局策略。
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    schema = None
    try:
        with orm.experiment_schema(password) as (sync_engine, schema):
            result, resources = asyncio.run(
                run_async(sync_engine.url, schema, experiment), loop_factory=loop_factory
            )
    finally:
        if schema is not None:
            orm.verify_schema_removed(password, schema)
    return result, resources, schema


def main():
    password = orm.connection_demo.read_password()
    for experiment in (connections, crud, transactions, implicit_io, loading, export_detail):
        result, resources, schema = run_experiment(password, experiment)
        print(experiment.__name__, result)
        print("释放前借出数、释放后原池借出数和闲置数", resources, "已清理", schema)


if __name__ == "__main__":
    main()
