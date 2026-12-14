"""使用独立 PostgreSQL 连接验证 Read Committed 下的 MVCC 和行级锁。"""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from queue import Empty, Queue
from time import monotonic, sleep
from uuid import uuid4

from psycopg import IsolationLevel, sql

from connection_demo import connect_lab, read_password


@dataclass(frozen=True)
class RowLockResult:
    """记录三组实验的数据库观测值，供命令行和集成测试共用。"""

    table_name: str
    isolation: str
    holder_pid: int
    waiter_pid: int
    blockers: tuple[int, ...]
    uncommitted_t001: int
    visible_t001: int
    committed_t002: int
    resumed_t001: int
    final_budgets: dict[str, int]


@contextmanager
def transaction(password: str, isolation: IsolationLevel = IsolationLevel.READ_COMMITTED):
    """在首次 SQL 前设置隔离级别，退出时提交或回滚并关闭独立连接。"""
    with connect_lab(password) as conn:
        conn.isolation_level = isolation
        conn.execute("SET LOCAL lock_timeout = '10s'")
        conn.execute("SET LOCAL statement_timeout = '15s'")
        yield conn


def decrement(conn, table: sql.Identifier, task_id: str) -> int:
    """在调用方事务内对指定行原子扣减 1，返回更新后的预算。"""
    return conn.execute(
        sql.SQL("UPDATE {} SET remaining_budget = remaining_budget - %s "
                "WHERE task_id = %s RETURNING remaining_budget").format(table),
        (1, task_id),
    ).fetchone()[0]


def update_t001(password: str, table: sql.Identifier, ready: Queue[int]) -> int:
    """工作线程用自己的连接发布后端 PID，更新 T001 并提交。"""
    with transaction(password) as conn:
        ready.put(conn.info.backend_pid)
        return decrement(conn, table, "T001")


def blocking_pids(observer, waiter_pid: int) -> tuple[int, ...]:
    """返回 PostgreSQL 当前报告的阻塞者后端 PID。"""
    return tuple(observer.execute("SELECT pg_blocking_pids(%s)", (waiter_pid,)).fetchone()[0])


def wait_for_blocker(observer, waiter_pid: int, holder_pid: int,
                     pending: Future[int]) -> tuple[int, ...]:
    """在 4 秒内用数据库确认指定阻塞关系，提前结束或超时均报错。"""
    deadline = monotonic() + 4
    while monotonic() < deadline:
        if pending.done():
            pending.result()
            raise AssertionError("T001 更新在事务 A 提交前已结束")
        blockers = blocking_pids(observer, waiter_pid)
        if holder_pid in blockers:
            return blockers
        sleep(0.05)  # 控制查询频率，等待成立的依据是数据库返回的 PID。
    raise TimeoutError(f"未观察到 PID {waiter_pid} 被 PID {holder_pid} 阻塞")


@contextmanager
def managed_tables(password, tables, initialize):
    """在同一事务中初始化本次实验表，退出时按依赖反序清理。"""
    with transaction(password) as setup:
        initialize(setup)
    try:
        yield
    finally:
        with transaction(password) as cleanup:
            for table in reversed(tables):
                cleanup.execute(sql.SQL("DROP TABLE {}").format(table))


@contextmanager
def experiment_table(password: str, name: str, tasks: list[tuple[str, str, int]]):
    """提交本次 UUID 表及初始任务，退出时只删除该表。"""
    table = sql.Identifier("public", name)

    def initialize(setup):
        """建表并写入初始任务，由外层事务提交。"""
        setup.execute(sql.SQL("CREATE TABLE {} (task_id text PRIMARY KEY, status text, "
                              "remaining_budget integer)").format(table))
        with setup.cursor() as cur:
            cur.executemany(sql.SQL("INSERT INTO {} VALUES (%s, %s, %s)").format(table),
                            tasks)

    with managed_tables(password, (table,), initialize):
        yield table


def start_blocked_update(password: str, table: sql.Identifier, executor: ThreadPoolExecutor,
                         observer, holder_pid: int) -> tuple[int, tuple[int, ...], Future[int]]:
    """启动独立事务更新 T001，确认被指定 PID 阻塞后交回结果句柄。"""
    ready = Queue(maxsize=1)
    pending = executor.submit(update_t001, password, table, ready)
    try:
        waiter_pid = ready.get(timeout=7)
    except Empty:
        if pending.done():
            pending.result()
        raise TimeoutError("未收到 T001 工作连接的后端 PID") from None
    blockers = wait_for_blocker(observer, waiter_pid, holder_pid, pending)
    return waiter_pid, blockers, pending


def run_demo(password: str) -> RowLockResult:
    """运行 MVCC 和行锁场景，返回真实数据库观测值。"""
    name = "row_lock_demo_" + uuid4().hex
    tasks = [("T001", "running", 5), ("T002", "running", 8)]
    with experiment_table(password, name, tasks) as table:
        select_budget = sql.SQL("SELECT remaining_budget FROM {} WHERE task_id = %s").format(table)
        # 异常时先退出 A 的连接并释放锁，再等待工作线程结束。
        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction(password) as holder:
                holder_pid = holder.info.backend_pid
                isolation = holder.execute("SHOW transaction_isolation").fetchone()[0]
                uncommitted = decrement(holder, table, "T001")

                with transaction(password) as reader:
                    visible = reader.execute(select_budget, ("T001",)).fetchone()[0]
                with transaction(password) as other_row:
                    decrement(other_row, table, "T002")
                with transaction(password) as observer:
                    committed_other = observer.execute(select_budget, ("T002",)).fetchone()[0]
                    waiter_pid, blockers, pending = start_blocked_update(
                        password, table, executor, observer, holder_pid
                    )
                # 已观测到等待，现在退出 holder 上下文并提交事务 A。
            resumed = pending.result(timeout=16)

        with transaction(password) as reader:
            final = dict(reader.execute(sql.SQL(
                "SELECT task_id, remaining_budget FROM {} ORDER BY task_id"
            ).format(table)).fetchall())
        return RowLockResult(name, isolation, holder_pid, waiter_pid, blockers,
                             uncommitted, visible, committed_other, resumed, final)


def main() -> None:
    """运行实验，按顺序打印已取得的观测结果。"""
    result = run_demo(read_password())
    print(f"实验表 public.{result.table_name}，隔离级别 {result.isolation}")
    print(f"事务 A（PID {result.holder_pid}）更新 T001，未提交预算 {result.uncommitted_t001}")
    print(f"实验一：A 提交前，独立连接普通 SELECT 读到 T001 预算 {result.visible_t001}")
    print(f"实验二：A 提交前，另一连接更新并提交 T002，新连接读到预算 {result.committed_t002}")
    print(f"实验三：PID {result.waiter_pid} 更新 T001 时被 PID {list(result.blockers)} 阻塞")
    print(f"A 提交后等待事务恢复并提交，T001 预算 {result.resumed_t001}")
    print("新连接读到最终预算", result.final_budgets)
    print("已清理实验表", result.table_name)


if __name__ == "__main__":
    main()
