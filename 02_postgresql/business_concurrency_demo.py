"""用独立 PostgreSQL 事务和 Windows spawn 进程验证预算预留及审批准入。"""

import multiprocessing as mp
from collections import Counter
from contextlib import contextmanager
from queue import Empty
from time import monotonic, sleep
from uuid import uuid4

from psycopg import errors, sql

from connection_demo import read_password
from row_lock_demo import blocking_pids, managed_tables, transaction
from transaction_retry_demo import retry_transaction


class ReservationRejected(Exception):
    """业务拒绝，交由外层事务回滚后再转成状态。"""


def table_names(prefix):
    """返回本组实验的任务、工具调用和审批表名。"""
    return tuple(f"{prefix}_{suffix}" for suffix in ("tasks", "calls", "approvals"))


def identifiers(prefix):
    """提供带 public 模式的 SQL 标识符，动态表名统一从这里引用。"""
    return tuple(sql.Identifier("public", name) for name in table_names(prefix))


@contextmanager
def business_tables(password, budget=3):
    """创建本组 UUID 表，插入两条任务、一条已批准审批，退出时清理。"""
    prefix = "business_" + uuid4().hex
    tasks, calls, approvals = identifiers(prefix)

    def initialize(conn):
        """创建有约束的实验表并写入初始状态。"""
        conn.execute(sql.SQL("""
            CREATE TABLE {} (
                task_id text PRIMARY KEY,
                status text NOT NULL CHECK (status IN ('running', 'done')),
                remaining_budget integer NOT NULL CHECK (remaining_budget >= 0),
                created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """).format(tasks))
        conn.execute(sql.SQL("""
            CREATE TABLE {} (
                task_id text NOT NULL REFERENCES {} (task_id),
                tool_call_id text NOT NULL,
                status text NOT NULL CHECK (status IN ('reserved', 'done')),
                created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT {} UNIQUE (task_id, tool_call_id)
            )
        """).format(calls, tasks, sql.Identifier(prefix + "_call_key")))
        conn.execute(sql.SQL("""
            CREATE TABLE {} (
                approval_id text PRIMARY KEY,
                task_id text NOT NULL REFERENCES {} (task_id),
                status text NOT NULL CHECK (status IN ('approved', 'executing')),
                created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """).format(approvals, tasks))
        conn.execute(sql.SQL("""
            INSERT INTO {} (task_id, status, remaining_budget) VALUES (%s, %s, %s), (%s, %s, %s)
        """).format(tasks), ("T001", "running", budget, "T002", "running", 3))
        conn.execute(sql.SQL("INSERT INTO {} (approval_id, task_id, status) VALUES (%s, %s, %s)")
                     .format(approvals), ("A001", "T001", "approved"))

    with managed_tables(password, (tasks, calls, approvals), initialize):
        yield prefix


def claim_in_transaction(conn, approvals, approval_id, task_id):
    """原子领取本任务的审批，事务提交由调用者负责。"""
    return conn.execute(sql.SQL("""
        UPDATE {} SET status = %s WHERE approval_id = %s AND task_id = %s AND status = %s
        RETURNING approval_id
    """).format(approvals), ("executing", approval_id, task_id, "approved")).fetchone() is not None


def reserve_in_transaction(conn, tasks, calls, task_id, call_id):
    """在调用者事务中扣减预算并写入预留，业务拒绝触发整笔回滚。"""
    updated = conn.execute(sql.SQL("""
        UPDATE {} SET remaining_budget = remaining_budget - %s
        WHERE task_id = %s AND status = %s AND remaining_budget > %s
        RETURNING remaining_budget
    """).format(tasks), (1, task_id, "running", 0)).fetchone()
    if updated is None:
        existing = conn.execute(sql.SQL(
            "SELECT 1 FROM {} WHERE task_id = %s AND tool_call_id = %s"
        ).format(calls), (task_id, call_id)).fetchone()
        if existing:
            raise ReservationRejected("duplicate")
        task = conn.execute(sql.SQL("SELECT status FROM {} WHERE task_id = %s")
                            .format(tasks), (task_id,)).fetchone()
        if task is None:
            raise ReservationRejected("task_not_found")
        if task[0] != "running":
            raise ReservationRejected("task_not_running")
        raise ReservationRejected("insufficient_budget")

    conn.execute(sql.SQL("""
        INSERT INTO {} (task_id, tool_call_id, status) VALUES (%s, %s, %s)
    """).format(calls), (task_id, call_id, "reserved"))


def execute_request(password, prefix, request, on_first=None):
    """提交一次业务请求，返回状态及实际 SQLSTATE。其他数据库异常继续传播。"""
    kind, task_id, call_id = request
    tasks, calls, approvals = identifiers(prefix)

    def operation(conn, attempt):
        """按审批、任务、工具记录的顺序访问写资源，所有操作共用事务。"""
        if attempt == 1 and on_first is not None:
            on_first(conn)
        if kind in ("approval", "joint"):
            if not claim_in_transaction(conn, approvals, "A001", task_id):
                return "not_claimed"
            if kind == "approval":
                return "claimed"
        reserve_in_transaction(conn, tasks, calls, task_id, call_id)
        return "reserved"

    try:
        status, _ = retry_transaction(password, operation)
    except ReservationRejected as exc:
        return str(exc), None
    except errors.UniqueViolation as exc:
        # 只将本组工具调用唯一约束的 23505 解释为重复调用。
        if (exc.diag.schema_name, exc.diag.table_name, exc.diag.constraint_name) != (
            "public", table_names(prefix)[1], prefix + "_call_key"
        ):
            raise
        return "duplicate", exc.sqlstate
    return status, None


def snapshot(conn, prefix):
    """读取预算、实际工具预留行与审批状态，供新连接核对。"""
    tasks, calls, approvals = identifiers(prefix)
    return {
        "budgets": dict(conn.execute(sql.SQL(
            "SELECT task_id, remaining_budget FROM {} ORDER BY task_id"
        ).format(tasks)).fetchall()),
        "calls": conn.execute(sql.SQL(
            "SELECT task_id, tool_call_id, status FROM {} ORDER BY task_id, tool_call_id"
        ).format(calls)).fetchall(),
        "approvals": dict(conn.execute(sql.SQL(
            "SELECT approval_id, status FROM {} ORDER BY approval_id"
        ).format(approvals)).fetchall()),
    }


def process_request(password, prefix, request, number, gate, ready, results):
    """子进程自行建立连接，对齐首次写入，并在事务结束后发回结果。"""
    def announce(conn):
        """发布操作系统 PID 和数据库后端 PID，等待父进程放行。"""
        ready.put((number, mp.current_process().pid, conn.info.backend_pid))
        gate.wait(timeout=20)

    results.put((number, *execute_request(password, prefix, request, announce)))


@contextmanager
def spawned_requests(password, prefix, requests):
    """启动独立进程，等待及异常清理均限制时间。"""
    ctx = mp.get_context("spawn")
    gate = ctx.Barrier(len(requests) + 1)
    ready, results = ctx.Queue(), ctx.Queue()
    processes = []
    deadline = monotonic() + 50
    try:
        for number, request in enumerate(requests):
            process = ctx.Process(target=process_request,
                                  args=(password, prefix, request, number, gate, ready, results))
            process.start()
            processes.append(process)
        yield gate, ready, results, deadline
        for process in processes:
            process.join(timeout=max(0, deadline - monotonic()))
            if process.is_alive():
                raise TimeoutError(f"子进程 {process.pid} 未按时退出")
            if process.exitcode != 0:
                raise RuntimeError(f"子进程 {process.pid} 异常退出，退出码 {process.exitcode}")
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=3)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
            process.close()
        for channel in (ready, results):
            channel.close()
            channel.join_thread()


def receive(channel, deadline, label):
    """在整组实验的截止时间内读取一条消息，缺失结果视为实验失败。"""
    try:
        return channel.get(timeout=max(0, deadline - monotonic()))
    except Empty:
        raise TimeoutError(f"未收到子进程{label}") from None


def run_race(password, kind):
    """运行预算、重复调用或审批竞争，返回已提交状态和独立进程证据。"""
    with business_tables(password) as prefix:
        count = 4 if kind == "approval" else 10
        request_kind = "approval" if kind == "approval" else "reserve"
        requests = [(request_kind, "T001", "same" if kind == "duplicate" else f"call{i:02}")
                    for i in range(count)]
        with spawned_requests(password, prefix, requests) as (gate, ready, results, deadline):
            gate.wait(timeout=20)
            participants = [receive(ready, deadline, "连接信息") for _ in requests]
            outcomes = [receive(results, deadline, "事务结果") for _ in requests]
        with transaction(password) as observer:
            final = snapshot(observer, prefix)
        return {"prefix": prefix, "participants": participants,
                "outcomes": dict(Counter(status for _, status, _ in outcomes)),
                "sqlstates": dict(Counter(code for _, _, code in outcomes if code)), "final": final}


def run_joint(password, case):
    """运行联合事务的正常提交、预算不足或预留唯一键冲突场景。"""
    with business_tables(password, budget=0 if case == "insufficient" else 3) as prefix:
        if case == "duplicate":
            seed = execute_request(password, prefix, ("reserve", "T001", "joint"))
            if seed != ("reserved", None):
                raise AssertionError(f"预置工具记录失败：{seed}")
        with transaction(password) as observer:
            before = snapshot(observer, prefix)
        outcome, sqlstate = execute_request(password, prefix, ("joint", "T001", "joint"))
        with transaction(password) as observer:
            final = snapshot(observer, prefix)
        return {"prefix": prefix, "outcome": outcome, "sqlstate": sqlstate,
                "before": before, "final": final}


def run_independent_tasks(password):
    """持有 T001 锁，确认同任务子进程被阻塞时 T002 子进程可独立提交。"""
    with business_tables(password) as prefix:
        tasks, _, _ = identifiers(prefix)
        requests = [("reserve", "T001", "blocked"), ("reserve", "T002", "independent")]
        with spawned_requests(password, prefix, requests) as (gate, ready, results, deadline):
            with transaction(password) as holder:
                holder_pid = holder.info.backend_pid
                holder.execute(sql.SQL("SELECT task_id FROM {} WHERE task_id = %s FOR UPDATE")
                               .format(tasks), ("T001",)).fetchone()
                gate.wait(timeout=20)
                participants = dict((number, (pid, backend)) for number, pid, backend in
                                    (receive(ready, deadline, "连接信息") for _ in requests))
                waiter_pid = participants[0][1]
                with transaction(password) as observer:
                    observation_deadline = monotonic() + 4
                    while holder_pid not in blocking_pids(observer, waiter_pid):
                        if monotonic() >= observation_deadline:
                            raise TimeoutError("未观察到 T001 的行锁等待")
                        sleep(0.05)
                    first = receive(results, min(deadline, monotonic() + 4), "T002 提交结果")
                    if first != (1, "reserved", None):
                        raise AssertionError(f"T002 应在 T001 锁释放前提交，实际先收到 {first}")
                    blockers = blocking_pids(observer, waiter_pid)
                    if holder_pid not in blockers:
                        raise AssertionError("T002 提交后，T001 应仍被持锁事务阻塞")
                    before_release = snapshot(observer, prefix)
            second = receive(results, deadline, "T001 提交结果")
        with transaction(password) as observer:
            final = snapshot(observer, prefix)
        return {"prefix": prefix, "holder_pid": holder_pid, "waiter_pid": waiter_pid,
                "blockers": blockers, "participants": participants, "before_release": before_release,
                "results": (first, second), "final": final}


def main():
    """运行所有场景，打印子进程结果和新连接读到的最终业务状态。"""
    password = read_password()
    for kind in ("budget", "duplicate", "approval"):
        print(kind, run_race(password, kind))
    for case in ("success", "insufficient", "duplicate"):
        print("joint_" + case, run_joint(password, case))
    print("independent", run_independent_tasks(password))


if __name__ == "__main__":
    main()
