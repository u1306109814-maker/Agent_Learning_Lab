"""用真实 PostgreSQL 演示 Repository 与 Service 的事务边界。"""

import asyncio
import json

from sqlalchemy import text, update

if __package__:
    from . import async_session_demo as base
    from .repositories import ApprovalRepository, TaskRepository, ToolCallRepository, UserRepository
    from .services import (
        ApprovalUnavailable, DiagnosisService, DuplicateToolCall, NoBudget, ToolExecutionService,
    )
else:
    import async_session_demo as base
    from repositories import ApprovalRepository, TaskRepository, ToolCallRepository, UserRepository
    from services import (
        ApprovalUnavailable, DiagnosisService, DuplicateToolCall, NoBudget, ToolExecutionService,
    )


async def access(factory, engine):
    async with factory() as session:
        user = await UserRepository().get_by_id(session, "U001")
        task = await TaskRepository().get_by_id(session, "T001")
        approval = await ApprovalRepository().get_by_id(session, "A001")
        call = await ToolCallRepository().get_by_call_id(session, "T001", "read")
        ids = user.user_id, task.task_id, approval.approval_id, call.id
        # flush 后同一 Session 仍可读到自己的修改，独立 Session 读取旧值。
        await ToolCallRepository().create_reserved(session, "T001", "local", {})
        await session.flush()
        local = await ToolCallRepository().get_by_call_id(session, "T001", "local")
        async with factory() as reader:
            visible = await ToolCallRepository().get_by_call_id(reader, "T001", "local")
        local_result = local.status, visible is None
    final = await base.snapshot(factory)
    service = DiagnosisService(factory)
    detail = await service.get_task_info("T001")
    missing = await service.get_task_info("missing")
    return ids, json.loads(json.dumps(detail)), missing, local_result, final


async def state(factory, approval_id="A001"):
    budget, calls = await base.snapshot(factory)
    async with factory() as reader:
        approval = await ApprovalRepository().get_by_id(reader, approval_id)
        return approval.status, budget, calls


async def success(factory, engine):
    service = ToolExecutionService(factory)
    reserved = await service.reserve("T001", "A001", "new", {"operation": "read"})
    committed = await state(factory)
    saved_id = await service.save_result("T001", "new", {"value": 7})
    missing = await service.save_result("T001", "missing", {"value": 7})
    async with factory() as reader:
        record = await ToolCallRepository().get_by_call_id(reader, "T001", "new")
        saved = record.id, record.status, record.tool_args, record.tool_result
    return reserved, committed, saved_id, missing, saved, await state(factory)


async def rejection(factory, engine, scenario):
    service = ToolExecutionService(factory)
    task_id = "other" if scenario == "approval" else "T001"
    call_id = "read" if scenario == "duplicate" else "new"
    if scenario == "budget":
        async with factory.begin() as session:
            await session.execute(
                update(base.Task).where(base.Task.task_id == "T001").values(remaining_budget=0)
            )
    before = await state(factory)
    try:
        await service.reserve(task_id, "A001", call_id, {})
    except (ApprovalUnavailable, NoBudget, DuplicateToolCall) as error:
        cause = error.__cause__
        constraint = (cause.orig.sqlstate, cause.orig.diag.constraint_name) if cause else None
        return type(error), constraint, before, await state(factory)
    raise AssertionError("预期预留失败")


async def concurrent(factory, engine):
    async with factory.begin() as session:
        task = await TaskRepository().get_by_id(session, "T001")
        task.remaining_budget = 2
        session.add_all([
            base.orm.ApprovalRecord(approval_id=f"A{i}", task_id="T001", status="approved")
            for i in range(4)
        ])

    barrier = asyncio.Barrier(4)
    observed = {}
    pids = set()

    class ObservedApprovals(ApprovalRepository):
        async def claim(self, session, task_id, approval_id):
            session.info["approval_id"] = approval_id
            observed[approval_id] = [session]
            pids.add(await session.scalar(text("SELECT pg_backend_pid()")))
            await barrier.wait()
            return await super().claim(session, task_id, approval_id)

    class ObservedTasks(TaskRepository):
        async def debit_budget(self, session, task_id):
            observed[session.info["approval_id"]].append(session)
            return await super().debit_budget(session, task_id)

    class ObservedCalls(ToolCallRepository):
        async def create_reserved(self, session, task_id, tool_call_id, tool_args):
            observed[session.info["approval_id"]].append(session)
            return await super().create_reserved(session, task_id, tool_call_id, tool_args)

    service = ToolExecutionService(
        factory, approvals=ObservedApprovals(), tasks=ObservedTasks(), calls=ObservedCalls()
    )

    async def work(i):
        try:
            return await service.reserve("T001", f"A{i}", f"call-{i}", {})
        except NoBudget:
            return None

    async with asyncio.TaskGroup() as group:
        jobs = [group.create_task(work(i)) for i in range(4)]
    results = [job.result() for job in jobs]
    async with factory() as reader:
        approval_repo = ApprovalRepository()
        approvals = [(await approval_repo.get_by_id(reader, f"A{i}")).status for i in range(4)]
    sessions = len({observed[f"A{i}"][0] for i in range(4)})
    same_session = all(all(session is chain[0] for session in chain) for chain in observed.values())
    steps = [len(observed[f"A{i}"]) for i in range(4)]
    return results, approvals, await base.snapshot(factory), sessions, len(pids), same_session, steps


def run(password, experiment):
    async def bounded(factory, engine):
        before = asyncio.all_tasks()
        async with asyncio.timeout(25):
            result = await experiment(factory, engine)
        if asyncio.all_tasks() - before:
            raise AssertionError("存在未退出的异步任务")
        return result

    return base.run_experiment(password, bounded)


def main():
    from functools import partial

    password = base.orm.connection_demo.read_password()
    scenarios = [
        ("基础访问与事务边界", access),
        ("联合提交与结果保存", success),
        *((name, partial(rejection, scenario=name)) for name in ("approval", "budget", "duplicate")),
        ("共享 Service 并发", concurrent),
    ]
    for name, experiment in scenarios:
        result, resources, schema = run(password, experiment)
        print(name, result)
        print("已清理", schema, "连接池", resources)


if __name__ == "__main__":
    main()
