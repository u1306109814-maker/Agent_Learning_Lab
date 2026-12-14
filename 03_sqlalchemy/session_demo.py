"""用真实 PostgreSQL 区分 Session 对象状态、SQL 执行和事务提交。"""

import json
from contextlib import contextmanager
from importlib import import_module

from sqlalchemy import event, inspect, select
from sqlalchemy.exc import IntegrityError, PendingRollbackError
from sqlalchemy.orm import selectinload, sessionmaker
from sqlalchemy.orm.exc import DetachedInstanceError

if __package__:
    orm = import_module(f"{__package__}.orm_model_demo")
else:
    import orm_model_demo as orm

Task = orm.DiagnosisTask
BUDGET = select(Task.remaining_budget).where(Task.task_id == "T001")


@contextmanager
def session_lab(password):
    """每组独立建表并初始化，退出时检查借出连接、物理连接及 Schema。"""
    with orm.experiment_schema(password) as (engine, schema):
        pool = engine.pool
        bind = engine.execution_options(isolation_level="READ COMMITTED")
        factory = sessionmaker(bind)
        with factory.begin() as session:
            task = Task(task_id="T001", status="running", remaining_budget=5)
            task.tool_calls.append(orm.ToolCall(id="C001", tool_call_id="read", tool_args={}))
            session.add(orm.User(user_id="U001", username="实验用户", tasks=[task]))
        yield factory, schema
        if pool.checkedout():
            raise AssertionError("仍有借出连接")
    # 复用原实验的 Engine.dispose()，检查原连接池而非 dispose 后新建的池。
    if pool.checkedout() or pool.checkedin():
        raise AssertionError("原连接池未释放")
    orm.verify_schema_removed(password, schema)


@contextmanager
def trace_sql(session):
    """只在指定窗口记录该实验 Engine 已成功执行的语句，不保存参数。"""
    engine = session.get_bind()
    verbs = []

    def record(conn, cursor, statement, parameters, context, executemany):
        verbs.append(statement.split(None, 1)[0].upper())

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield verbs
    finally:
        event.remove(engine, "after_cursor_execute", record)


def read_budget(factory):
    """新 Session 直接读取标量列，避免返回 Identity Map 中的对象。"""
    with factory() as reader:
        return reader.scalar(BUDGET)


def transactions(factory):
    """用不同目标值区分未提交、显式提交、自动提交和异常回滚。"""
    result = {}

    def observe(label, task):
        result[label] = (read_budget(factory), inspect(task).detached, pool.checkedout())

    with factory() as session:
        pool = session.get_bind().pool
        task = session.get(Task, "T001")
        task.remaining_budget = 4
        session.flush()
        result["uncommitted"] = session.scalar(BUDGET)
    observe("close", task)

    with factory() as session:
        task = session.get(Task, "T001")
        task.remaining_budget = 3
        session.commit()
    observe("commit", task)

    with factory.begin() as session:
        task = session.get(Task, "T001")
        task.remaining_budget = 2
    observe("begin", task)

    class InjectedError(Exception):
        """只捕获本实验主动注入的错误。"""

    try:
        with factory.begin() as session:
            task = session.get(Task, "T001")
            task.remaining_budget = 1
            with trace_sql(session) as sql:
                session.flush()
                result["before_error"] = (session.scalar(BUDGET), sql)
            if result["before_error"] != (1, ["UPDATE", "SELECT"]):
                raise AssertionError("未确认实际写入")
            raise InjectedError()
    except InjectedError:
        observe("error", task)
    return result


def visibility(factory):
    """两次均从 5 开始，先验证回滚，再验证提交。"""
    result = {}
    for action in ("rollback", "commit"):
        with factory() as a, factory() as b:
            result["isolation"] = (a.connection().get_isolation_level(), b.connection().get_isolation_level())
            task = a.get(Task, "T001")
            with trace_sql(a) as sql:
                task.remaining_budget = 4
                assigned = sql.copy()
                a.flush()
                flushed = sql.copy()
                # 两个标量 SELECT 都真正访问数据库。B 在同一事务中再次查询。
                own = a.scalar(BUDGET)
                other = b.scalar(BUDGET)
                if action == "rollback":
                    a.rollback()
                else:
                    a.commit()
                after = b.scalar(BUDGET)
            result[action] = (assigned, flushed, own, other, after, sql)
    return result


def autoflush(factory):
    """默认查询先刷新；关闭自动刷新时，提交仍会写入待处理修改。"""
    with factory() as a:
        task = a.get(Task, "T001")
        task.remaining_budget = 4
        with trace_sql(a) as automatic:
            own = a.scalar(BUDGET)
        other = read_budget(factory)
        a.rollback()

    with factory() as a:
        task = a.get(Task, "T001")
        task.remaining_budget = 4
        with trace_sql(a) as controlled, a.no_autoflush:
            old = a.scalar(BUDGET)
            before_commit = controlled.copy()
            a.commit()
    return {"default": (automatic, own, other),
            "disabled": (before_commit, old, controlled, read_budget(factory))}


def recover(factory):
    """真实 CHECK 失败后，在原 Session 中验证必须主动回滚。"""
    with factory() as session:
        task = session.get(Task, "T001")
        task.remaining_budget = -1
        try:
            session.scalar(BUDGET)
        except IntegrityError as error:
            failure = (type(error), error.orig.sqlstate, error.orig.diag.constraint_name)
        else:
            raise AssertionError("负预算未触发 CHECK")
        try:
            session.scalar(BUDGET)
        except PendingRollbackError as error:
            blocked = type(error)
        else:
            raise AssertionError("失败的 Session 仍可执行查询")
        session.rollback()
        with trace_sql(session) as sql:
            session.refresh(task)
        return failure, blocked, sql, task.remaining_budget, session.scalar(BUDGET), read_budget(factory)


def identity(factory):
    """保留强引用，区分主键查找命中和显式重载。"""
    with factory() as a:
        isolation = a.connection().get_isolation_level()
        with trace_sql(a) as first:
            original = a.get(Task, "T001")
        with trace_sql(a) as second:
            again = a.get(Task, "T001")
        with factory.begin() as b:
            writer = b.get(Task, "T001")
            writer.remaining_budget = 3
        with trace_sql(a) as cached:
            stale = original.remaining_budget
            third = a.get(Task, "T001")
            cached_budget = third.remaining_budget
        with trace_sql(a) as reloaded:
            a.refresh(original)
        return {
            "isolation": isolation, "same": original is again is third, "distinct": writer is not original,
            "budgets": (stale, cached_budget, original.remaining_budget),
            "sql": (first, second, cached, reloaded),
        }


def lifecycle(factory):
    """单独使用无子记录的 T002，排除外键约束对删除演示的干扰。"""
    task = Task(task_id="T002", user_id="U001", remaining_budget=5)
    results = {}

    def observe(label):
        state = inspect(task)
        phase = next(name for name in ("transient", "pending", "persistent", "deleted", "detached")
                     if getattr(state, name))
        with factory() as reader:
            exists = reader.scalar(select(Task.task_id).where(Task.task_id == "T002")) is not None
        results[label] = (phase, exists)

    observe("new")
    with factory() as session:
        session.add(task)
        observe("add")
        session.flush()
        observe("flush")
        session.commit()
        observe("commit")
    observe("close")

    with factory() as session:
        task = session.get(Task, "T002")
        session.delete(task)
        session.flush()
        observe("delete_flush")
        session.rollback()
        observe("delete_rollback")
        session.delete(task)
        session.flush()
        session.commit()
        observe("delete_commit")
    return results


def expiration(factory):
    """五个独立 Session，防止提前读取污染后一个场景。"""
    results = {}
    with factory(expire_on_commit=True) as session:
        task = session.get(Task, "T001")
        session.commit()
        expired = "remaining_budget" in inspect(task).expired_attributes
        with trace_sql(session) as sql:
            results["reload"] = (expired, task.remaining_budget, sql)

    with factory(expire_on_commit=True) as session:
        task = session.get(Task, "T001")
        session.commit()
    try:
        _ = task.remaining_budget
    except DetachedInstanceError as error:
        results["expired_detached"] = type(error)
    else:
        raise AssertionError("过期属性在脱离后仍可重载")

    with factory(expire_on_commit=False) as session:
        task = session.get(Task, "T001")
        session.commit()
    unloaded = "tool_calls" in inspect(task).unloaded
    budget = task.remaining_budget
    try:
        _ = task.tool_calls
    except DetachedInstanceError as error:
        results["lazy"] = (budget, unloaded, type(error))
    else:
        raise AssertionError("脱离对象意外加载了关系")

    query = select(Task).where(Task.task_id == "T001").options(selectinload(Task.tool_calls))
    with factory(expire_on_commit=False) as session:
        with trace_sql(session) as eager_sql:
            task = session.scalars(query).one()
        session.commit()
    with trace_sql(session) as after_close:
        results["eager"] = ([call.tool_call_id for call in task.tool_calls], eager_sql, after_close)

    with factory.begin() as session:
        task = session.scalars(query).one()
        data = {
            "task_id": task.task_id, "status": task.status, "remaining_budget": task.remaining_budget,
            "tool_calls": [{"tool_call_id": c.tool_call_id, "status": c.status} for c in task.tool_calls],
        }
    with trace_sql(session) as serialization_sql:
        results["export"] = (data, json.dumps(data, ensure_ascii=False), serialization_sql)
    return results


def main():
    password = orm.connection_demo.read_password()
    for run in (transactions, visibility, autoflush, recover, identity, lifecycle, expiration):
        with session_lab(password) as (factory, schema):
            print(run.__name__, schema, run(factory))
        print("连接池已释放，Schema 已独立核实删除", schema)


if __name__ == "__main__":
    main()
