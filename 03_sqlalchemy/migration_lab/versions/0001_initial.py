"""创建四张业务表。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().version_table_schema
    op.create_table(
        "users",
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
        schema=schema,
    )
    op.create_table(
        "diagnosis_tasks",
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("remaining_budget", sa.Integer(), server_default="8", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("task_id", name="pk_diagnosis_tasks"),
        sa.ForeignKeyConstraint(["user_id"], [f"{schema}.users.user_id"], name="fk_diagnosis_tasks_user"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled', 'pending_approval')",
            name="ck_diagnosis_tasks_status",
        ),
        sa.CheckConstraint("remaining_budget >= 0", name="ck_diagnosis_tasks_budget"),
        schema=schema,
    )
    op.create_index(
        "ix_diagnosis_tasks_user_created_desc", "diagnosis_tasks",
        ["user_id", sa.text("created_at DESC")], schema=schema,
    )
    op.create_index(
        "ix_diagnosis_tasks_user_status", "diagnosis_tasks", ["user_id", "status"], schema=schema,
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("tool_call_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="reserved", nullable=False),
        sa.Column("tool_args", JSONB(), nullable=False),
        sa.Column("tool_result", JSONB(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_tool_calls"),
        sa.ForeignKeyConstraint(["task_id"], [f"{schema}.diagnosis_tasks.task_id"], name="fk_tool_calls_task"),
        sa.UniqueConstraint("task_id", "tool_call_id", name="uq_tool_calls_task_call"),
        sa.CheckConstraint(
            "status IN ('reserved', 'executing', 'success', 'failed', 'unknown', 'cancelled')",
            name="ck_tool_calls_status",
        ),
        schema=schema,
    )
    op.create_table(
        "approval_records",
        sa.Column("approval_id", sa.Text(), nullable=False),
        sa.Column("task_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.PrimaryKeyConstraint("approval_id", name="pk_approval_records"),
        sa.ForeignKeyConstraint(
            ["task_id"], [f"{schema}.diagnosis_tasks.task_id"], name="fk_approval_records_task",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'executing', 'completed', 'failed', 'unknown')",
            name="ck_approval_records_status",
        ),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().version_table_schema
    for name in ("approval_records", "tool_calls", "diagnosis_tasks", "users"):
        op.drop_table(name, schema=schema)
