"""用真实 PostgreSQL 验证声明式映射、数据库约束和关联加载。"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from importlib import import_module
from uuid import uuid4

from sqlalchemy import JSON, event, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.schema import CreateSchema, DropSchema

if __package__:
    connection_demo = import_module(f"{__package__}.connection_demo")
    models = import_module(f"{__package__}.models")
else:
    import connection_demo
    import models

Base, User = models.Base, models.User
DiagnosisTask, ToolCall, ApprovalRecord = models.DiagnosisTask, models.ToolCall, models.ApprovalRecord
EXAMPLE_TIME = datetime(2026, 12, 14, 14, 30, tzinfo=timezone(timedelta(hours=8)))
EXAMPLE_ARGS = {"工具": "设备读取", "次数": 2, "启用": True, "选项": {"通道": [1, 3], "单位": "度"}}


@contextmanager
def experiment_schema(password):
    """事务内创建 UUID Schema 和四张表，成功后才负责清理该 Schema。"""
    schema = "orm_model_" + uuid4().hex
    engine = connection_demo.create_lab_engine(password)
    try:
        mapped = engine.execution_options(schema_translate_map={None: schema})
        with mapped.begin() as conn:
            conn.execute(CreateSchema(schema))
            Base.metadata.create_all(conn, checkfirst=False)
        try:
            yield mapped, schema
        finally:
            with mapped.begin() as conn:
                Base.metadata.drop_all(conn)
                # 不使用 CASCADE，若出现额外对象则拒绝删除并报告。
                conn.execute(DropSchema(schema))
    finally:
        engine.dispose()


def verify_schema_removed(password, schema):
    """用另一 Engine 建立独立连接，向 PostgreSQL 确认该 Schema 已删除。"""
    engine = connection_demo.create_lab_engine(password)
    try:
        with engine.connect() as conn:
            if inspect(conn).has_schema(schema):
                raise AssertionError(f"本轮 Schema 仍然存在：{schema}")
    finally:
        engine.dispose()


def inspect_structure(engine, schema):
    """反射真实数据库结构。Inspector 需要显式传入 Schema 名称。"""
    with engine.connect() as conn:
        inspector = inspect(conn)
        return {
            table: {
                "columns": {column["name"]: (column["type"].compile(dialect=engine.dialect), column["nullable"])
                            for column in inspector.get_columns(table, schema=schema)},
                "pk": inspector.get_pk_constraint(table, schema=schema),
                "fk": inspector.get_foreign_keys(table, schema=schema),
                "checks": inspector.get_check_constraints(table, schema=schema),
                "unique": inspector.get_unique_constraints(table, schema=schema),
                "indexes": inspector.get_indexes(table, schema=schema),
            }
            for table in sorted(inspector.get_table_names(schema=schema))
        }


def seed_example(engine):
    """建立双向对象关系并提交两个任务及对应工具调用。"""
    user = User(user_id="U001", username="示例用户")
    first = DiagnosisTask(task_id="T001", remaining_budget=0, status="running", created_at=EXAMPLE_TIME)
    second = DiagnosisTask(task_id="T002")
    user.tasks.append(first)
    second.user = user
    call = ToolCall(id="C001", tool_call_id="read", tool_args=EXAMPLE_ARGS, tool_result=None, task=first)
    second.tool_calls.append(ToolCall(id="C002", tool_call_id="read", tool_args={}, tool_result=JSON.NULL))
    approval = ApprovalRecord(approval_id="A001", status="approved")
    first.approval_records.append(approval)
    synchronized = {
        "user_tasks": first.user is user and second in user.tasks,
        "task_calls": call in first.tool_calls and second.tool_calls[0].task is second,
        "task_approvals": approval.task is first and approval in first.approval_records,
    }
    with Session(engine) as session, session.begin():
        session.add(user)
    return synchronized


def read_example(engine):
    """以一个全新的 Session 核对持久化的外键、对象关系及 JSONB 空值。"""
    with Session(engine) as session:
        user = session.get(User, "U001")
        task = session.get(DiagnosisTask, "T001")
        call = session.get(ToolCall, "C001")
        approval = session.get(ApprovalRecord, "A001")
        json_types = session.execute(select(
            ToolCall.id, ToolCall.tool_result.is_(None), func.jsonb_typeof(ToolCall.tool_result)
        ).order_by(ToolCall.id))
        return {
            "task_ids": sorted(child.task_id for child in user.tasks),
            "relationships": {
                "user_tasks": task in user.tasks and task.user is user and task.user_id == user.user_id,
                "task_calls": call in task.tool_calls and call.task is task and call.task_id == task.task_id,
                "task_approvals": (approval in task.approval_records and approval.task is task
                                   and approval.task_id == task.task_id),
            },
            "budget": task.remaining_budget,
            "created_at": task.created_at,
            "tool_args": call.tool_args,
            "tool_results": (call.tool_result, session.get(ToolCall, "C002").tool_result),
            "json_types": {call_id: (sql_null, json_type) for call_id, sql_null, json_type in json_types},
            "same_call": [(item.task_id, item.tool_call_id) for item in
                          session.scalars(select(ToolCall).order_by(ToolCall.task_id))],
        }


def check_constraints(engine):
    """每个不合法对象在独立事务中 flush，汇总真实 SQLSTATE 及约束信息。"""
    cases = {
        "duplicate_pk": User(user_id="U001", username="另一个用户"),
        "duplicate_username": User(user_id="invalid", username="示例用户"),
        "missing_user": DiagnosisTask(task_id="invalid", user_id="missing"),
        "missing_tool_task": ToolCall(id="invalid", task_id="missing", tool_call_id="read", tool_args={}),
        "missing_approval_task": ApprovalRecord(approval_id="invalid", task_id="missing"),
        "negative_budget": DiagnosisTask(task_id="invalid", user_id="U001", remaining_budget=-1),
        "bad_task_status": DiagnosisTask(task_id="invalid", user_id="U001", status="invalid"),
        "bad_tool_status": ToolCall(id="invalid", task_id="T001", tool_call_id="invalid",
                                    status="invalid", tool_args={}),
        "bad_approval_status": ApprovalRecord(approval_id="invalid", task_id="T001", status="invalid"),
        "null_username": User(user_id="invalid", username=None),
        "duplicate_call": ToolCall(id="invalid", task_id="T001", tool_call_id="read", tool_args={}),
    }
    failures = {}
    with Session(engine) as session:
        for label, instance in cases.items():
            try:
                with session.begin():
                    session.add(instance)
                    session.flush()
            except IntegrityError as error:
                # 此时上下文已经回滚，下一组用例可以安全启动新事务。
                diag = error.orig.diag
                failures[label] = (error.orig.sqlstate, diag.constraint_name or diag.column_name, diag.schema_name)
            else:
                raise AssertionError(f"数据库未拒绝约束用例 {label}")
        return failures


def compare_loading(engine):
    """提交 10 个用户与 30 条任务，再用新 Session 分别统计两种读取。"""
    with Session(engine) as session, session.begin():
        session.add_all(
            User(user_id=f"U{i:02}", username=f"user-{i:02}", tasks=[
                DiagnosisTask(task_id=f"T{i:02}-{j}") for j in range(3)
            ]) for i in range(10)
        )

    def measure(statement):
        """只统计这一次 SELECT 及其关联加载过程。"""
        count = 0

        def count_select(conn, cursor, statement, parameters, context, executemany):
            """仅统计 SQLAlchemy 编译出的 SELECT 语句。"""
            nonlocal count
            if context.compiled is not None and context.compiled.statement.is_select:
                count += 1

        event.listen(engine, "before_cursor_execute", count_select)
        try:
            with Session(engine) as session:
                rows = [(user.user_id, sorted(task.task_id for task in user.tasks))
                        for user in session.scalars(statement)]
            return count, rows
        finally:
            event.remove(engine, "before_cursor_execute", count_select)

    users = select(User).order_by(User.user_id)
    return measure(users), measure(users.options(selectinload(User.tasks)))


def main():
    """运行结构、约束、映射和 N+1 对照，并独立核查两组 Schema 清理。"""
    password = connection_demo.read_password()
    with experiment_schema(password) as (engine, schema):
        print("model schema", schema)
        print("structure", inspect_structure(engine, schema))
        print("in-memory relationships", seed_example(engine))
        print("constraint errors", check_constraints(engine))
        print("persisted example", read_example(engine))
    verify_schema_removed(password, schema)
    print("removed", schema)

    with experiment_schema(password) as (engine, schema):
        print("loading schema", schema)
        (lazy, lazy_rows), (eager, eager_rows) = compare_loading(engine)
        print("N+1", dict(users=len(lazy_rows), tasks=sum(len(tasks) for _, tasks in lazy_rows),
                          lazy_selects=lazy, selectin_selects=eager, equal=lazy_rows == eager_rows))
    verify_schema_removed(password, schema)
    print("removed", schema)


if __name__ == "__main__":
    main()
