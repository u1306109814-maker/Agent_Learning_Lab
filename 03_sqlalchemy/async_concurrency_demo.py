"""异步并发与故障边界实验。只操作本轮 UUID Schema，不调用外部工具。"""

import asyncio
from importlib import import_module

from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

if __package__:
    base = import_module(f"{__package__}.async_session_demo")
    from .repositories import ApprovalRepository, TaskRepository, ToolCallRepository
    from .services import is_duplicate_tool_call
else:
    import async_session_demo as base
    from repositories import ApprovalRepository, TaskRepository, ToolCallRepository
    from services import is_duplicate_tool_call

Task, Call, Approval = base.Task, base.ToolCall, base.orm.ApprovalRecord
tasks, approvals_repo, calls = TaskRepository(), ApprovalRepository(), ToolCallRepository()


async def prepare(factory, budget):
    """只清除本轮 UUID Schema 内 T001 的种子和前一对照组记录。"""
    async with factory.begin() as session:
        await session.execute(delete(Call).where(Call.task_id == "T001",
                                                 Call.tool_call_id.in_(["read", "existing"])))
        await session.execute(update(Task).where(Task.task_id == "T001").values(remaining_budget=budget))


async def race(count, work):
    """所有参与者到齐后同时放行。任何异常都会让 TaskGroup 等待其他任务清理。"""
    barrier = asyncio.Barrier(count)

    async def participant(i):
        await barrier.wait()
        return await work(i)

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(participant(i)) for i in range(count)]
    return [task.result() for task in tasks]


async def permits(sem, count):
    """用公开接口重新取得全部许可，不读取内部计数器。"""
    acquired = 0
    try:
        async with asyncio.timeout(2):
            for _ in range(count):
                await sem.acquire()
                acquired += 1
        return acquired
    finally:
        for _ in range(acquired):
            sem.release()


async def isolation(factory, engine):
    sem = asyncio.Semaphore(3)
    together = asyncio.Event()
    sessions, active = set(), set()
    peak = 0

    async def work(_):
        nonlocal peak
        async with sem, factory() as session:
            sessions.add(session)  # 保留引用，避免对象地址被重复利用。
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            if pid in active:
                raise AssertionError("并发共享了同一数据库连接")
            active.add(pid)
            try:
                peak = max(peak, len(active))
                if len(active) == 3:
                    together.set()
                # 前三位保持事务和连接，直到三个独立后端都到齐。
                await together.wait()
                return await session.scalar(base.BUDGET)
            finally:
                active.remove(pid)

    values = await race(10, work)
    return len(sessions), peak, values, engine.pool.checkedout(), await permits(sem, 3)


class NoBudget(Exception):
    """本实验的 T001 已固定存在且处于 running 状态。"""


async def debit(session):
    remaining = await tasks.debit_budget(session, "T001")
    if remaining is None:
        raise NoBudget()
    return remaining


async def reserve(session, call_id, args=None):
    """行主键与请求编号独立，重复请求只能由业务联合唯一约束判定。"""
    remaining = await debit(session)
    await calls.create_reserved(session, "T001", call_id, args if args is not None else {})
    return remaining


def duplicate_reason(error):
    if not is_duplicate_tool_call(error):
        raise error
    return error.orig.sqlstate, error.orig.diag.constraint_name


async def request(factory, call_id):
    try:
        async with factory.begin() as session:
            remaining = await reserve(session, call_id)
    except NoBudget:
        return "insufficient_budget"
    except IntegrityError as error:
        return duplicate_reason(error)
    return remaining  # 包括成功扣到 0，且此时已退出事务上下文。


async def budget(factory, engine):
    await prepare(factory, 3)
    results = await race(10, lambda i: request(factory, f"call-{i}"))
    return results, await base.snapshot(factory)


async def duplicates(factory, engine):
    await prepare(factory, 10)
    results = await race(10, lambda _: request(factory, "same"))
    return results, await base.snapshot(factory)


async def claim(session, task_id="T001"):
    return await approvals_repo.claim(session, task_id, "A001")


async def approval_status(factory):
    async with factory() as reader:
        return await reader.scalar(select(Approval.status).where(Approval.approval_id == "A001"))


async def approvals(factory, engine):
    async def take(_):
        async with factory.begin() as session:
            approval = await claim(session)
        return approval

    async with factory.begin() as session:
        mismatch = await claim(session, "other")
    return mismatch, await race(4, take), await approval_status(factory)


async def joint(factory, engine):
    """固定审批 → 任务 → 工具顺序，三个场景各用独立事务。"""
    observations = {}
    for label, initial in (("empty", 0), ("duplicate", 5), ("success", 5)):
        await prepare(factory, initial)
        if label == "duplicate":
            await request(factory, "existing")
        before = await base.snapshot(factory)
        remaining = None
        try:
            async with factory.begin() as session:
                claimed = await claim(session)
                if claimed is None:
                    raise AssertionError("未领取到本轮审批")
                call_id = "existing" if label == "duplicate" else "new"
                remaining = await reserve(session, call_id)
                await session.flush()
        except NoBudget:
            reason = "insufficient_budget"
        except IntegrityError as error:
            reason = duplicate_reason(error)
        else:
            reason = "committed"
        observations[label] = (claimed, remaining, reason, before,
                               await base.snapshot(factory), await approval_status(factory))
    return observations


async def probe(factory, engine):
    """先检查归还，再用新连接验证读写能力和本轮是否存在锁等待。"""
    borrowed = engine.pool.checkedout()
    async with factory.begin() as reader:
        await reader.execute(text("SET LOCAL lock_timeout = '2s'"))
        one = await reader.scalar(text("SELECT 1"))
        waiting = await reader.scalar(text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE application_name = current_setting('application_name') AND wait_event_type = 'Lock'"
        ))
        value = await reader.scalar(base.BUDGET.with_for_update())
    return borrowed, one, waiting, value


async def statement_timeout(factory, engine):
    try:
        async with factory.begin() as session:
            inside = await debit(session)
            await session.execute(text("SET LOCAL statement_timeout = '150ms'"))
            await session.execute(text("SELECT pg_sleep(3)"))
    except DBAPIError as error:
        if error.orig.sqlstate != "57014":
            raise
        return inside, error.orig.sqlstate, await probe(factory, engine)
    raise AssertionError("未触发 statement_timeout")


async def lock_timeout(factory, engine):
    locked, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with factory.begin() as session:
            await session.scalar(base.BUDGET.with_for_update())
            locked.set()
            await release.wait()

    async with asyncio.TaskGroup() as group:
        group.create_task(holder())
        await locked.wait()
        try:
            async with factory.begin() as session:
                await session.execute(text("SET LOCAL lock_timeout = '150ms'"))
                # B 在等待行锁之前的写入也必须回滚。
                claimed = await claim(session)
                await debit(session)
        except DBAPIError as error:
            code = error.orig.sqlstate
            if code != "55P03":
                raise
        else:
            raise AssertionError("未触发 lock_timeout")
        finally:
            release.set()
    recovered = await probe(factory, engine)
    async with factory.begin() as session:
        await debit(session)
    return claimed, code, recovered, await approval_status(factory), await base.snapshot(factory)


async def user_cancel(factory, engine):
    sem = asyncio.Semaphore(1)
    ready, hold = asyncio.Event(), asyncio.Event()
    received = None
    inside = None

    async def worker():
        nonlocal inside, received
        async with sem, factory.begin() as session:
            inside = await debit(session)
            ready.set()
            try:
                await hold.wait()
            except asyncio.CancelledError as error:
                received = type(error)
                raise

    async with asyncio.TaskGroup() as group:
        job = group.create_task(worker())
        await ready.wait()
        job.cancel()
        try:
            await job
        except asyncio.CancelledError as error:
            if not job.cancelled() or asyncio.current_task().cancelling():
                raise
            propagated = type(error)
        else:
            raise AssertionError("取消未传播")
    return inside, received, propagated, job.cancelled(), await permits(sem, 1), await probe(factory, engine)


async def client_timeout(factory, engine):
    """只在扣减完成后启动客户端期限，数据库超时是更长的安全后备。"""
    deadline = asyncio.timeout(None)
    cancelled_in_query = False
    try:
        async with deadline:
            async with factory.begin() as session:
                await session.execute(text("SET LOCAL statement_timeout = '5s'"))
                inside = await debit(session)
                deadline.reschedule(asyncio.get_running_loop().time() + 0.25)
                try:
                    await session.execute(text("SELECT pg_sleep(3)"))
                except asyncio.CancelledError:
                    cancelled_in_query = True
                    raise
                raise AssertionError("长查询未被取消")
    except TimeoutError as error:
        if not deadline.expired():
            raise
        return inside, cancelled_in_query, type(error), await probe(factory, engine)


class InjectedFailure(Exception):
    """应用层故障注入，未中断实际网络或数据库服务。"""


async def reconcile(factory, task_id, call_id, args):
    """只核对已提交的预留证据。任何查询结果都不授予外部执行权限。"""
    async with factory() as reader:
        call = await calls.get_by_call_id(reader, task_id, call_id)
        if call is None:
            return "UNKNOWN", False
        if call.tool_args != args:
            return "MISMATCH", False
        return "CONFIRMED", False


async def commit_recovery(factory, engine):
    await prepare(factory, 5)
    args = {"operation": "set", "device": "demo", "value": 1}
    results = {}
    for stage, call_id in (("before", "pre"), ("after", "post")):
        try:
            async with factory.begin() as session:
                remaining = await reserve(session, call_id, args)
                await session.flush()
                if stage == "before":
                    raise InjectedFailure("提交前中断")
            raise InjectedFailure("提交完成后模拟响应丢失")
        except InjectedFailure:
            decision = await reconcile(factory, "T001", call_id, args)
            results[stage] = (remaining, decision, await base.snapshot(factory))
    results["mismatch"] = await reconcile(factory, "T001", "post", {**args, "value": 2})
    results["repeat"] = await reconcile(factory, "T001", "post", args)
    results["final"] = await base.snapshot(factory)
    return results


def fake_write(history, call_id, *, lose_reply=False):
    """写入历史就是可检查的模拟副作用。"""
    history.append(call_id)
    if lose_reply:
        raise TimeoutError("模拟写入已生效但未收到响应")
    return {"applied": True}


def unknown_write(history, call_id):
    """离线决策：超时先保留 UNKNOWN，随后只读核对模拟设备历史。"""
    try:
        fake_write(history, call_id, lose_reply=True)
    except TimeoutError:
        return "UNKNOWN", history.count(call_id) == 1
    raise AssertionError("预期响应丢失")


async def tool_recovery(factory, engine):
    await prepare(factory, 5)
    history = []
    if await request(factory, "lost") != 4:
        raise AssertionError("模拟写入前未预留")
    unknown = unknown_write(history, "lost")
    after_unknown = await base.snapshot(factory)

    if await request(factory, "save") != 3:
        raise AssertionError("保存实验前未预留")
    payload = fake_write(history, "save")

    async def save(*, fail):
        async with factory.begin() as session:
            if await calls.save_result(session, "T001", "save", payload) is None:
                raise AssertionError("找不到待保存的工具记录")
            if fail:
                raise InjectedFailure("结果写入后、提交前中断")

    try:
        await save(fail=True)
    except InjectedFailure:
        before_retry = await base.snapshot(factory)
        await save(fail=False)  # 只保存已有结果，不重新执行工具。
    async with factory() as reader:
        saved = await reader.scalar(select(Call.tool_result).where(
            Call.task_id == "T001", Call.tool_call_id == "save"
        ))
    return unknown, after_unknown, before_retry, await base.snapshot(factory), saved, history


GROUPS = (
    (isolation,), (budget,), (duplicates, approvals), (joint,),
    (statement_timeout, lock_timeout), (user_cancel, client_timeout),
    (commit_recovery, tool_recovery),
)


def run(password, experiment):
    """复用原有事件循环和 Schema 生命周期，为每个场景设置独立上限。"""
    async def bounded(factory, engine):
        previous = asyncio.all_tasks()
        async with asyncio.timeout(25):
            result = await experiment(factory, engine)
        pending = asyncio.all_tasks() - previous
        if pending:
            raise AssertionError(f"遗留任务：{len(pending)}")
        return result

    return base.run_experiment(password, bounded)


def main():
    password = base.orm.connection_demo.read_password()
    for number, group in enumerate(GROUPS, 1):
        for experiment in group:
            result, resources, schema = run(password, experiment)
            print(f"实验 {number} {experiment.__name__}", result)
            print("已清理", schema, "连接池", resources)


if __name__ == "__main__":
    main()
