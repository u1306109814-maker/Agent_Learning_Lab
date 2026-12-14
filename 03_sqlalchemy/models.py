"""声明四张 PostgreSQL 实验业务表及其 ORM 双向关系。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (CheckConstraint, DateTime, ForeignKey, Index, Integer,
                        MetaData, Text, UniqueConstraint, func)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """为实验表提供共享元数据，并统一主键约束名称。"""

    metadata = MetaData(naming_convention={"pk": "pk_%(table_name)s"})


class User(Base):
    """诊断任务所属的用户。"""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("username", name="uq_users_username"),)

    user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    username: Mapped[str] = mapped_column(Text)
    tasks: Mapped[list[DiagnosisTask]] = relationship(back_populates="user")


class DiagnosisTask(Base):
    """带状态、预算和创建时间的诊断任务。"""

    __tablename__ = "diagnosis_tasks"

    task_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id", name="fk_diagnosis_tasks_user"))
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    remaining_budget: Mapped[int] = mapped_column(Integer, server_default="8")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled', 'pending_approval')",
            name="ck_diagnosis_tasks_status",
        ),
        CheckConstraint("remaining_budget >= 0", name="ck_diagnosis_tasks_budget"),
        Index("ix_diagnosis_tasks_user_created_desc", "user_id", created_at.desc()),
        Index("ix_diagnosis_tasks_user_status", "user_id", "status"),
    )

    user: Mapped[User] = relationship(back_populates="tasks")
    tool_calls: Mapped[list[ToolCall]] = relationship(back_populates="task")
    approval_records: Mapped[list[ApprovalRecord]] = relationship(back_populates="task")


class ToolCall(Base):
    """任务下的一次工具调用，同一任务内的调用 ID 唯一。"""

    __tablename__ = "tool_calls"
    __table_args__ = (
        CheckConstraint("status IN ('reserved', 'executing', 'success', 'failed', 'unknown', 'cancelled')",
                        name="ck_tool_calls_status"),
        UniqueConstraint("task_id", "tool_call_id", name="uq_tool_calls_task_call"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("diagnosis_tasks.task_id", name="fk_tool_calls_task"))
    tool_call_id: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="reserved")
    tool_args: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    tool_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    task: Mapped[DiagnosisTask] = relationship(back_populates="tool_calls")


class ApprovalRecord(Base):
    """关联到诊断任务的审批记录。"""

    __tablename__ = "approval_records"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'executing', 'completed', 'failed', 'unknown')",
            name="ck_approval_records_status",
        ),
    )

    approval_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("diagnosis_tasks.task_id", name="fk_approval_records_task"))
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    task: Mapped[DiagnosisTask] = relationship(back_populates="approval_records")
