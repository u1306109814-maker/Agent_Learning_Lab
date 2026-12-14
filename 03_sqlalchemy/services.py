"""Service 管理事务和 Session 生命周期，向调用方返回普通数据。"""

from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

if __package__:
    from .repositories import ApprovalRepository, TaskRepository, ToolCallRepository
else:
    from repositories import ApprovalRepository, TaskRepository, ToolCallRepository


class ApprovalUnavailable(Exception):
    """审批无法为指定任务领取。"""


class NoBudget(Exception):
    """指定任务不满足预算扣减条件。"""


class DuplicateToolCall(Exception):
    """同一任务已存在指定工具调用编号。"""


def is_duplicate_tool_call(error: IntegrityError) -> bool:
    """仅匹配 PostgreSQL 工具调用联合唯一约束。"""
    return (
        getattr(error.orig, "sqlstate", None) == "23505"
        and getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        == "uq_tool_calls_task_call"
    )


class DiagnosisService:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory
        self._tasks = TaskRepository()

    async def get_task_info(self, task_id: str) -> dict[str, str | int] | None:
        async with self._factory() as session:
            task = await self._tasks.get_by_id(session, task_id)
            if task is None:
                return None
            return {
                "task_id": task.task_id,
                "status": task.status,
                "remaining_budget": task.remaining_budget,
            }


class ToolExecutionService:
    def __init__(
        self, factory: async_sessionmaker[AsyncSession], *,
        approvals: ApprovalRepository | None = None,
        tasks: TaskRepository | None = None,
        calls: ToolCallRepository | None = None,
    ) -> None:
        self._factory = factory
        self._approvals = approvals if approvals is not None else ApprovalRepository()
        self._tasks = tasks if tasks is not None else TaskRepository()
        self._calls = calls if calls is not None else ToolCallRepository()

    async def reserve(
        self, task_id: str, approval_id: str, tool_call_id: str, tool_args: dict[str, Any]
    ) -> dict[str, str | int]:
        async with self._factory.begin() as session:
            if await self._approvals.claim(session, task_id, approval_id) is None:
                raise ApprovalUnavailable(approval_id)
            remaining = await self._tasks.debit_budget(session, task_id)
            if remaining is None:
                raise NoBudget(task_id)
            try:
                record_id = await self._calls.create_reserved(session, task_id, tool_call_id, tool_args)
                await session.flush()
            except IntegrityError as error:
                if is_duplicate_tool_call(error):
                    raise DuplicateToolCall(tool_call_id) from error
                raise
        return {"record_id": record_id, "remaining_budget": remaining}

    async def save_result(
        self, task_id: str, tool_call_id: str, result: dict[str, Any]
    ) -> str | None:
        async with self._factory.begin() as session:
            record_id = await self._calls.save_result(session, task_id, tool_call_id, result)
        return record_id
