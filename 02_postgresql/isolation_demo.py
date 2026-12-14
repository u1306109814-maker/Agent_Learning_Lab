"""实测 PostgreSQL 的语句快照、事务快照及 Serializable 并发约束。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier
from uuid import uuid4

from psycopg import IsolationLevel, errors, sql

from connection_demo import read_password
from row_lock_demo import decrement, experiment_table, transaction


INITIAL_TASKS = [("T001", "running", 5), ("T002", "running", 8)]


@dataclass(frozen=True)
class SnapshotResult:
    """记录 A 两次查询和事务结束后新连接的预算及任务数。"""

    table_name: str
    isolation: str
    first: tuple[int, int]
    second: tuple[int, int]
    final: tuple[int, int]


@dataclass(frozen=True)
class WorkerResult:
    """记录一个写事务看到的任务数、提交结果及失败阶段。"""

    task_id: str
    isolation: str
    count: int
    sqlstate: str | None = None
    failed_at: str | None = None


@dataclass(frozen=True)
class LimitResult:
    """记录两笔事务的实际结果及新连接看到的任务 ID。"""

    table_name: str
    workers: tuple[WorkerResult, WorkerResult]
    final_tasks: tuple[str, ...]


def run_snapshot(password: str, isolation: IsolationLevel) -> SnapshotResult:
    """在指定隔离级别下重复查询，中间由 B 更新预算、插入任务并提交。"""
    name = "isolation_snapshot_" + uuid4().hex
    with experiment_table(password, name, INITIAL_TASKS) as table:
        query = sql.SQL(
            "SELECT (SELECT remaining_budget FROM {table} WHERE task_id = %s), "
            "(SELECT count(*) FROM {table} WHERE status = %s)"
        ).format(table=table)
        params = ("T001", "running")
        with transaction(password, isolation) as reader:
            actual_level = reader.execute("SHOW transaction_isolation").fetchone()[0]
            first = reader.execute(query, params).fetchone()
            with transaction(password) as writer:
                decrement(writer, table, "T001")
                writer.execute(sql.SQL("INSERT INTO {} VALUES (%s, %s, %s)").format(table),
                               ("T003", "running", 6))
            second = reader.execute(query, params).fetchone()
        with transaction(password) as observer:
            final = observer.execute(query, params).fetchone()
        return SnapshotResult(name, actual_level, first, second, final)


def assign_user(password: str, table: sql.Identifier, user_id: str) -> None:
    """在并发约束实验表中加入用户字段，并归属初始任务。"""
    with transaction(password) as setup:
        setup.execute(sql.SQL("ALTER TABLE {} ADD COLUMN user_id text").format(table))
        setup.execute(sql.SQL("UPDATE {} SET user_id = %s").format(table), (user_id,))


def running_tasks(conn, table: sql.Identifier, user_id: str) -> tuple[str, ...]:
    """查询指定用户当前快照中的 running 任务 ID。"""
    rows = conn.execute(sql.SQL(
        "SELECT task_id FROM {} WHERE user_id = %s AND status = %s ORDER BY task_id"
    ).format(table), (user_id, "running")).fetchall()
    return tuple(row[0] for row in rows)


def insert_running_task(conn, table: sql.Identifier, user_id: str, task_id: str) -> None:
    """在调用方事务中为指定用户插入一条模拟任务。"""
    conn.execute(sql.SQL(
        "INSERT INTO {} (task_id, status, remaining_budget, user_id) VALUES (%s, %s, %s, %s)"
    ).format(table), (task_id, "running", 5, user_id))


def start_task(password: str, isolation: IsolationLevel, table: sql.Identifier, user_id: str,
               task_id: str, barrier: Barrier) -> WorkerResult:
    """在独立事务内检查用户任务数量，等另一个事务查完后插入并提交。"""
    stage = "SELECT"
    try:
        with transaction(password, isolation) as conn:
            actual_level = conn.execute("SHOW transaction_isolation").fetchone()[0]
            count = len(running_tasks(conn, table, user_id))
            if count != 2:
                raise AssertionError(f"{task_id} 预期读到 2 条任务，实际读到 {count}")
            barrier.wait()
            stage = "INSERT"
            insert_running_task(conn, table, user_id, task_id)
            stage = "COMMIT"
    except errors.SerializationFailure as exc:
        # 在事务上下文外捕获，失败事务已结束并关闭连接。
        if isolation != IsolationLevel.SERIALIZABLE or stage == "SELECT":
            raise
        return WorkerResult(task_id, actual_level, count, exc.sqlstate, stage)
    return WorkerResult(task_id, actual_level, count)


def run_task_limit(password: str, isolation: IsolationLevel) -> LimitResult:
    """让两笔事务分别尝试为同一用户新增一条任务，核对提交后的任务集合。"""
    name = "isolation_limit_" + uuid4().hex
    user_id = "U001"
    with experiment_table(password, name, INITIAL_TASKS) as table:
        assign_user(password, table, user_id)

        barrier = Barrier(2, timeout=8)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(start_task, password, isolation, table, user_id, "T003", barrier)
            second = executor.submit(start_task, password, isolation, table, user_id, "T004", barrier)
            workers = (first.result(timeout=30), second.result(timeout=30))

        with transaction(password) as observer:
            final_tasks = running_tasks(observer, table, user_id)
        return LimitResult(name, workers, final_tasks)


def main() -> None:
    """运行快照和并发约束试验，打印数据库观测值。"""
    password = read_password()
    for level in (IsolationLevel.READ_COMMITTED, IsolationLevel.REPEATABLE_READ):
        result = run_snapshot(password, level)
        print(f"快照 {result.isolation}，public.{result.table_name}")
        print(f"预算与任务数：第一次 {result.first}，第二次 {result.second}，新连接 {result.final}")
    for level in (IsolationLevel.REPEATABLE_READ, IsolationLevel.SERIALIZABLE):
        limit = run_task_limit(password, level)
        print(f"并发约束 {limit.workers[0].isolation}，public.{limit.table_name}")
        for worker in limit.workers:
            outcome = (f"{worker.failed_at} 收到 {worker.sqlstate}，事务已回滚"
                       if worker.sqlstate else "提交成功")
            print(f"{worker.task_id} 读到 {worker.count} 条任务，{outcome}")
        print(f"新连接读到 {len(limit.final_tasks)} 条 running 任务 {limit.final_tasks}")


if __name__ == "__main__":
    main()
