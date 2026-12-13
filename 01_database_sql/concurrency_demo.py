"""在独立文件库中验证预算竞争和审批执行准入，不调用外部工具。"""

import multiprocessing as mp
import sqlite3
import threading
from collections import Counter
from contextlib import closing
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from time import monotonic

from database import get_connection, init_db
from transaction_demo import reserve_in_transaction, reserve_tool_call


def _claim(conn: sqlite3.Connection, approval_id: str, task_id: str) -> bool:
    """同时检查任务归属，防止用一个任务的审批为另一个任务扣款。"""
    updated = conn.execute(
        """UPDATE approval_records SET status = ?
           WHERE approval_id = ? AND task_id = ? AND status = ?""",
        ("executing", approval_id, task_id, "approved"),
    )
    return updated.rowcount == 1


def claim_approval(approval_id: str, task_id: str, db_path: Path) -> bool:
    """只有更新一行且正常提交后才返回 True。"""
    with closing(get_connection(db_path)) as conn, conn:
        conn.execute("BEGIN")
        claimed = _claim(conn, approval_id, task_id)
    return claimed


def claim_and_reserve(
    approval_id: str, task_id: str, record_id: str, tool_call_id: str,
    tool_name: str, db_path: Path,
) -> str:
    """审批领取、预算扣减和工具登记共用一个事务。"""
    with closing(get_connection(db_path)) as conn, conn:
        conn.execute("BEGIN")
        if not _claim(conn, approval_id, task_id):
            return "not_claimed"
        result = reserve_in_transaction(conn, task_id, record_id, tool_call_id, tool_name)
        if result != "reserved":
            conn.rollback()
    return result


def setup_demo(path: Path, budget: int = 3) -> None:
    """每组实验使用一个新文件，所有参与者共享同一任务和审批。"""
    init_db(path)
    with closing(get_connection(path)) as conn, conn:
        conn.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", ("u1", "测试用户"))
        conn.execute(
            """INSERT INTO diagnosis_tasks (task_id, user_id, device_id, status, remaining_budget)
               VALUES (?, ?, ?, ?, ?)""",
            ("t1", "u1", "dev1", "running", budget),
        )
        conn.execute(
            "INSERT INTO approval_records (approval_id, task_id, status) VALUES (?, ?, ?)",
            ("a1", "t1", "approved"),
        )


def snapshot(path: Path) -> tuple[int, str, int, int]:
    """新连接读取剩余预算、审批状态、工具记录总数及 reserved 数量。"""
    with closing(get_connection(path)) as conn:
        return conn.execute(
            """SELECT t.remaining_budget, a.status, COUNT(c.id),
                      COUNT(CASE WHEN c.status = ? THEN 1 END)
               FROM diagnosis_tasks t JOIN approval_records a ON a.task_id = t.task_id
               LEFT JOIN tool_calls c ON c.task_id = t.task_id
               WHERE t.task_id = ? AND a.approval_id = ?
               GROUP BY t.task_id, a.approval_id""",
            ("reserved", "t1", "a1"),
        ).fetchone()


def _worker(path: Path, case: str, number: int, barrier, results) -> None:
    """屏障只对齐开始时刻。每个请求进入业务函数后自行创建连接。"""
    barrier.wait(timeout=20)
    try:
        if case == "approval":
            outcome = "claimed" if claim_approval("a1", "t1", path) else "not_claimed"
        else:
            call_id = "same" if case == "duplicate" else f"call{number}"
            outcome = reserve_tool_call("t1", f"r{number}", call_id, "read", path)
    except sqlite3.Error as error:
        # 只在实验统计边界归类，保留 SQLITE_BUSY、SQLITE_LOCKED 和约束错误的区别。
        outcome = getattr(error, "sqlite_errorname", str(error))
    results.put(outcome)


def run_race(path: Path, case: str, processes: bool) -> Counter:
    """进程使用 Windows 兼容的 spawn，整组共享等待上限。"""
    count = 4 if case == "approval" else 10
    ctx = mp.get_context("spawn")
    worker = ctx.Process if processes else threading.Thread
    barrier = ctx.Barrier(count) if processes else threading.Barrier(count)
    results = ctx.Queue() if processes else Queue()
    started = []
    deadline = monotonic() + 40
    try:
        for number in range(count):
            job = worker(target=_worker, args=(path, case, number, barrier, results))
            job.start()
            started.append(job)
        for job in started:
            job.join(timeout=max(0, deadline - monotonic()))
            if job.is_alive():
                raise TimeoutError("并发实验等待超时")
            if processes and job.exitcode != 0:
                raise RuntimeError(f"子进程异常退出：{job.exitcode}")
        # 每个参与者只发送一个短状态码，缺少结果时不允许静默通过。
        return Counter(results.get(timeout=1) for _ in started)
    finally:
        if processes:
            for job in started:
                if job.is_alive():
                    job.terminate()
                    job.join(timeout=2)
            results.close()


def report(label: str, outcomes: Counter, path: Path) -> None:
    budget, status, total, reserved = snapshot(path)
    success = outcomes["reserved"] + outcomes["claimed"]
    print(f"{label}：成功 {success}，失败 {outcomes.total() - success}，{dict(outcomes)}")
    print(f"  剩余预算 {budget}，审批 {status}，工具记录 {total} 条（reserved {reserved} 条）")


def main() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for processes, mode in [(False, "线程"), (True, "进程")]:
            for case, label in [("budget", "不同调用"), ("duplicate", "重复调用")]:
                path = root / f"{case}-{processes}.db"
                setup_demo(path)
                report(mode + label, run_race(path, case, processes), path)

        path = root / "approval.db"
        setup_demo(path)
        report("4 进程领取审批", run_race(path, "approval", True), path)

        for label, budget in [("成功", 3), ("预算不足", 0), ("插入冲突", 3)]:
            path = root / f"joint-{label}.db"
            setup_demo(path, budget)
            if label == "插入冲突":
                reserve_tool_call("t1", "previous", "call1", "read", path)
            print(f"联合事务（{label}）开始前：预算、审批、总数、预留数 {snapshot(path)}")
            try:
                result = claim_and_reserve("a1", "t1", "r1", "call1", "read", path)
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                    raise
                result = error.sqlite_errorname
            report("联合事务结束", Counter([result]), path)


if __name__ == "__main__":
    main()
