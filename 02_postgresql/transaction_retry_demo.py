"""在真实 PostgreSQL 上演示死锁、锁等待超时及完整事务的有限重试。"""

from concurrent.futures import ThreadPoolExecutor
from random import uniform
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

from psycopg import IsolationLevel, errors, sql

from connection_demo import read_password
from isolation_demo import INITIAL_TASKS, assign_user, insert_running_task, running_tasks
from row_lock_demo import decrement, experiment_table, transaction


def retry_transaction(password, operation, *, isolation=IsolationLevel.READ_COMMITTED,
                      max_attempts=3, time_budget=10.0, base_delay=0.05):
    """执行 operation(conn, attempt)，提交后返回结果和此前失败的 SQLSTATE。

    使用单调时钟限制新尝试的启动时间。每次尝试管理自己的事务和连接，
    operation 只执行可随事务回滚的数据库工作及实验内的协调。
    """
    if max_attempts < 1 or time_budget <= 0 or base_delay < 0:
        raise ValueError("尝试次数和时间预算须为正数，退避基准不得为负")
    deadline = monotonic() + time_budget
    failures = []
    for attempt in range(1, max_attempts + 1):
        try:
            with transaction(password, isolation) as conn:
                result = operation(conn, attempt)
            return result, tuple(failures)
        except (errors.DeadlockDetected, errors.SerializationFailure) as exc:
            if attempt == max_attempts:
                raise
            # 只有退出事务上下文后才退避。每次在指数窗口内均匀取随机值。
            failures.append(exc.sqlstate)
            delay = uniform(0, base_delay * 2 ** (attempt - 1))
            if delay >= deadline - monotonic():
                raise
            sleep(delay)
            if monotonic() >= deadline:
                raise


def budgets(conn, table):
    """返回调用方事务当前可见的任务预算。"""
    return dict(conn.execute(sql.SQL(
        "SELECT task_id, remaining_budget FROM {} ORDER BY task_id"
    ).format(table)).fetchall())


def run_budget_pair(password: str, *, reverse_order: bool, retry: bool = False) -> dict:
    """用相反或相同加锁顺序更新两条任务，并从新连接核对最终预算。"""
    name = "retry_budget_" + uuid4().hex
    with experiment_table(password, name, INITIAL_TASKS) as table:
        with transaction(password) as observer:
            deadlock_timeout, can_detect = observer.execute(
                "SELECT current_setting('deadlock_timeout'), "
                "current_setting('deadlock_timeout')::interval < interval '9 seconds'"
            ).fetchone()
        if reverse_order and not can_detect:
            raise RuntimeError("服务端死锁检测超时与 10 秒锁等待上限之间缺少余量")
        barrier = Barrier(2, timeout=8)

        def worker(order):
            """每次尝试更新两行。仅相反顺序的首次尝试在持有第一把锁时会合。"""
            def update(conn, attempt):
                """扣减两条任务各 1，制造冲突的会合仅执行一次。"""
                if attempt == 1 and not reverse_order:
                    barrier.wait()
                decrement(conn, table, order[0])
                if attempt == 1 and reverse_order:
                    barrier.wait()
                decrement(conn, table, order[1])

            try:
                _, failures = retry_transaction(password, update, max_attempts=3 if retry else 1)
            except errors.DeadlockDetected as exc:
                if retry:
                    raise
                return {"attempts": 1, "committed": False, "sqlstates": (exc.sqlstate,)}
            return {"attempts": len(failures) + 1, "committed": True, "sqlstates": failures}

        order = ("T001", "T002")
        other = tuple(reversed(order)) if reverse_order else order
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(worker, order)
            second = executor.submit(worker, other)
            workers = (first.result(timeout=40), second.result(timeout=40))
        with transaction(password) as observer:
            final = budgets(observer, table)
        return {"table": name, "deadlock_timeout": deadlock_timeout, "workers": workers, "budgets": final}


def run_lock_timeout(password: str) -> dict:
    """让 B 在扣减 T002 后等待 T001 超时，核对回滚和释放锁后的更新。"""
    name = "retry_timeout_" + uuid4().hex
    with experiment_table(password, name, INITIAL_TASKS) as table:
        attempts = []

        def update(conn, attempt):
            """在同一事务中先修改 T002，再以短锁等待上限更新 T001。"""
            attempts.append(attempt)
            conn.execute("SET LOCAL lock_timeout = '250ms'")
            decrement(conn, table, "T002")
            decrement(conn, table, "T001")

        with transaction(password) as holder:
            holder.execute(sql.SQL("SELECT task_id FROM {} WHERE task_id = %s FOR UPDATE").format(table),
                           ("T001",)).fetchone()
            try:
                retry_transaction(password, update)
            except errors.LockNotAvailable as exc:
                sqlstate = exc.sqlstate
            else:
                raise AssertionError("预期更新 T001 时发生锁等待超时")
            with transaction(password) as observer:
                after_rollback = budgets(observer, table)
        with transaction(password) as writer:
            decrement(writer, table, "T001")
        with transaction(password) as observer:
            final = budgets(observer, table)
        return {"table": name, "attempts": tuple(attempts), "sqlstate": sqlstate,
                "after_rollback": after_rollback, "budgets": final}


def run_serializable_retry(password: str) -> dict:
    """复用同一用户的任务上限场景，重试时重新计数并拒绝超限插入。"""
    name = "retry_limit_" + uuid4().hex
    user_id = "U001"
    with experiment_table(password, name, INITIAL_TASKS) as table:
        assign_user(password, table, user_id)
        barrier = Barrier(2, timeout=8)
        winner_committed = Event()

        def worker(task_id):
            """执行一次业务领取尝试，记录每次事务实际看到的任务数。"""
            counts = []

            def start_task(conn, attempt):
                """首次查询后会合，重试在赢家提交后用新事务重新计数。"""
                if attempt > 1 and not winner_committed.wait(timeout=5):
                    raise TimeoutError("未等到另一笔任务事务提交")
                count = len(running_tasks(conn, table, user_id))
                counts.append(count)
                if attempt == 1:
                    if count != 2:
                        raise AssertionError(f"预期首次读到 2 条任务，实际 {count}")
                    barrier.wait()
                if count >= 3:
                    return False
                insert_running_task(conn, table, user_id, task_id)
                return True

            created, failures = retry_transaction(password, start_task, isolation=IsolationLevel.SERIALIZABLE)
            if created:
                winner_committed.set()
            return {"task": task_id, "counts": tuple(counts), "created": created, "sqlstates": failures}

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(worker, "T003")
            second = executor.submit(worker, "T004")
            workers = (first.result(timeout=35), second.result(timeout=35))
        with transaction(password) as observer:
            final = running_tasks(observer, table, user_id)
        return {"table": name, "workers": workers, "tasks": final}


def main() -> None:
    """执行全部场景并打印提交结果及实际数据库状态。"""
    password = read_password()
    print("真实死锁", run_budget_pair(password, reverse_order=True))
    print("统一加锁顺序", run_budget_pair(password, reverse_order=False))
    print("锁等待超时", run_lock_timeout(password))
    print("死锁重试", run_budget_pair(password, reverse_order=True, retry=True))
    print("序列化失败重试", run_serializable_retry(password))


if __name__ == "__main__":
    main()
