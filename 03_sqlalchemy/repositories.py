"""使用调用方传入的 AsyncSession 执行数据库操作。"""

from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

if __package__:
    from .models import ApprovalRecord, DiagnosisTask, ToolCall, User
else:
    from models import ApprovalRecord, DiagnosisTask, ToolCall, User


class UserRepository:
    async def get_by_id(self, session: AsyncSession, user_id: str) -> User | None:
        return await session.get(User, user_id)


class TaskRepository:
    async def get_by_id(self, session: AsyncSession, task_id: str) -> DiagnosisTask | None:
        return await session.get(DiagnosisTask, task_id)

    async def debit_budget(self, session: AsyncSession, task_id: str) -> int | None:
        return await session.scalar(
            update(DiagnosisTask)
            .where(
                DiagnosisTask.task_id == task_id,
                DiagnosisTask.status == "running",
                DiagnosisTask.remaining_budget > 0,
            )
            .values(remaining_budget=DiagnosisTask.remaining_budget - 1)
            .returning(DiagnosisTask.remaining_budget)
        )


class ApprovalRepository:
    async def get_by_id(self, session: AsyncSession, approval_id: str) -> ApprovalRecord | None:
        return await session.get(ApprovalRecord, approval_id)

    async def claim(self, session: AsyncSession, task_id: str, approval_id: str) -> str | None:
        return await session.scalar(
            update(ApprovalRecord)
            .where(
                ApprovalRecord.approval_id == approval_id,
                ApprovalRecord.task_id == task_id,
                ApprovalRecord.status == "approved",
            )
            .values(status="executing")
            .returning(ApprovalRecord.approval_id)
        )


class ToolCallRepository:
    async def get_by_call_id(
        self, session: AsyncSession, task_id: str, tool_call_id: str
    ) -> ToolCall | None:
        return await session.scalar(
            select(ToolCall).where(ToolCall.task_id == task_id, ToolCall.tool_call_id == tool_call_id)
        )

    async def create_reserved(
        self, session: AsyncSession, task_id: str, tool_call_id: str, tool_args: dict[str, Any]
    ) -> str:
        record_id = uuid4().hex
        session.add(ToolCall(
            id=record_id, task_id=task_id, tool_call_id=tool_call_id,
            status="reserved", tool_args=tool_args,
        ))
        return record_id

    async def save_result(
        self, session: AsyncSession, task_id: str, tool_call_id: str, result: dict[str, Any]
    ) -> str | None:
        """为已有调用保存成功结果，找不到记录时返回 None。"""
        return await session.scalar(
            update(ToolCall)
            .where(ToolCall.task_id == task_id, ToolCall.tool_call_id == tool_call_id)
            .values(status="success", tool_result=result)
            .returning(ToolCall.id)
        )
