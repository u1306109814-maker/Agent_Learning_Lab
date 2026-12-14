"""用 PostgreSQL 独立事务演示提前锁定与跳过锁定行的任务领取。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import uuid4

from psycopg import sql

from connection_demo import read_password
from row_lock_demo import decrement, experiment_table, start_blocked_update, transaction


@dataclass(frozen=True)
class EarlyLockResult:
    """提前加锁场景的预算和阻塞关系。"""

    table_name: str
    isolation: str
    holder_pid: int
    waiter_pid: int
    blockers: tuple[int, ...]
    locked_budget: int
    visible_budget: int
    committed_t002: int
    resumed_t001: int
    final_budgets: dict[str, int]


@dataclass(frozen=True)
class ClaimResult:
    """记录两个事务选中的任务及提交前后的状态。"""

    table_name: str
    worker_a_task: str
    worker_b_task: str
    before_a_commit: dict[str, str]
    final_statuses: dict[str, str]


def run_early_lock(password: str) -> EarlyLockResult:
    """A 只执行锁定查询，观察普通读取、不同任务更新和同一任务等待。"""
    name = "early_lock_demo_" + uuid4().hex
    tasks = [("T001", "running", 5), ("T002", "running", 8)]
    with experiment_table(password, name, tasks) as table:
        select_budget = sql.SQL("SELECT remaining_budget FROM {} WHERE task_id = %s").format(table)
        # 异常时 A 先退出事务释放锁，之后再回收工作线程。
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction(password) as holder:
                isolation = holder.execute("SHOW transaction_isolation").fetchone()[0]
                holder_pid = holder.info.backend_pid
                locked_budget = holder.execute(
                    select_budget + sql.SQL(" FOR UPDATE"), ("T001",)
                ).fetchone()[0]

                with transaction(password) as reader:
                    visible_budget = reader.execute(select_budget, ("T001",)).fetchone()[0]
                with transaction(password) as other_row:
                    decrement(other_row, table, "T002")
                with transaction(password) as observer:
                    committed_t002 = observer.execute(select_budget, ("T002",)).fetchone()[0]
                    waiter_pid, blockers, pending = start_blocked_update(
                        password, table, executor, observer, holder_pid
                    )
            resumed_t001 = pending.result(timeout=16)

        with transaction(password) as reader:
            final_budgets = dict(reader.execute(sql.SQL(
                "SELECT task_id, remaining_budget FROM {} ORDER BY task_id"
            ).format(table)).fetchall())
        return EarlyLockResult(name, isolation, holder_pid, waiter_pid, blockers, locked_budget,
                               visible_budget, committed_t002, resumed_t001, final_budgets)


def run_skip_locked(password: str) -> ClaimResult:
    """让两个独立事务领取不同任务，返回第三方连接观测到的状态。"""
    name = "skip_locked_demo_" + uuid4().hex
    tasks = [(f"T{number:03}", "pending", 5) for number in range(1, 5)]
    with experiment_table(password, name, tasks) as table:
        next_task = sql.SQL(
            "SELECT task_id FROM {} WHERE status = %s ORDER BY task_id LIMIT 1 FOR UPDATE"
        ).format(table)
        mark_running = sql.SQL("UPDATE {} SET status = %s WHERE task_id = %s").format(table)
        select_statuses = sql.SQL("SELECT task_id, status FROM {} ORDER BY task_id").format(table)

        with transaction(password) as worker_a:
            task_a = worker_a.execute(next_task, ("pending",)).fetchone()[0]
            # A 保持第一条任务为 pending 并持锁，B 先领取第二条然后提交。
            with transaction(password) as worker_b:
                task_b = worker_b.execute(
                    next_task + sql.SQL(" SKIP LOCKED"), ("pending",)
                ).fetchone()[0]
                worker_b.execute(mark_running, ("running", task_b))
            with transaction(password) as observer:
                before_a_commit = dict(observer.execute(select_statuses).fetchall())
            worker_a.execute(mark_running, ("running", task_a))

        with transaction(password) as reader:
            final_statuses = dict(reader.execute(select_statuses).fetchall())
        return ClaimResult(name, task_a, task_b, before_a_commit, final_statuses)


def main() -> None:
    """运行两个场景，在事务和清理结束后打印观测结果。"""
    password = read_password()
    lock = run_early_lock(password)
    print(f"SELECT FOR UPDATE，隔离级别 {lock.isolation}，实验表 public.{lock.table_name}")
    print(f"A 锁定 T001（预算 {lock.locked_budget}），普通 SELECT 读到 {lock.visible_budget}")
    print(f"A 提交前 T002 已提交，预算 {lock.committed_t002}")
    print(f"T001 更新 PID {lock.waiter_pid} 的阻塞者 {list(lock.blockers)}，A 的 PID {lock.holder_pid}")
    print(f"A 提交后等待更新恢复，T001 预算 {lock.resumed_t001}，最终预算 {lock.final_budgets}")

    claim = run_skip_locked(password)
    print(f"SKIP LOCKED，实验表 public.{claim.table_name}")
    print(f"A 锁定 {claim.worker_a_task}，B 跳过该行并领取 {claim.worker_b_task}")
    print("B 已提交且 A 未提交时", claim.before_a_commit)
    print("两个事务提交后", claim.final_statuses)
    print("两张实验表已清理")


if __name__ == "__main__":
    main()
