"""通过真实 PostgreSQL 和公开 PoolEvents 观察 SQLAlchemy QueuePool。"""

from contextlib import ExitStack, contextmanager
from importlib import import_module
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import errors
from sqlalchemy import event, text
from sqlalchemy.exc import TimeoutError as PoolTimeout


# 兼顾脚本入口与 pytest 的包式导入，避免碰到上一实验的同名模块。
if __package__:
    connection_demo = import_module(f"{__package__}.connection_demo")
else:
    import connection_demo


class PoolTrace:
    """以实际后端 PID 记录连接池事件，并保留物理连接供关闭检查。"""

    def __init__(self, engine):
        """注册监听器，监听器只记录事件，不访问数据库。"""
        self.events = {name: [] for name in ("connect", "checkout", "checkin", "close", "invalidate")}
        self.physical = {}
        event.listen(engine, "connect", self.on_connect)
        event.listen(engine, "checkout", self.on_checkout)
        event.listen(engine, "checkin", self.on_checkin)
        event.listen(engine, "close", self.on_close)
        event.listen(engine, "invalidate", self.on_invalidate)

    def on_connect(self, dbapi_connection, record):
        """记录新建的 Psycopg 物理连接。"""
        pid = dbapi_connection.info.backend_pid
        record.info["backend_pid"] = pid
        self.physical[pid] = dbapi_connection
        self.events["connect"].append(pid)

    def on_checkout(self, dbapi_connection, record, proxy):
        """记录向调用者借出的后端。"""
        self.events["checkout"].append(record.info.get("backend_pid"))

    def on_checkin(self, dbapi_connection, record):
        """记录归还的后端，失效记录可没有 PID。"""
        self.events["checkin"].append(record.info.get("backend_pid"))

    def on_close(self, dbapi_connection, record):
        """记录收到物理关闭事件的后端。"""
        self.events["close"].append(record.info.get("backend_pid"))

    def on_invalidate(self, dbapi_connection, record, exception):
        """记录被标记为失效的后端。"""
        self.events["invalidate"].append(record.info.get("backend_pid"))

    def report(self, pool):
        """在 Engine 释放后汇总原连接池状态和 Psycopg 的 closed 标志。"""
        return {
            "events": self.events,
            "closed_pids": sorted(pid for pid, conn in self.physical.items() if conn.closed),
            "disposed_pool": pool_state(pool),
        }


def pool_state(pool):
    """返回 QueuePool 的公开容量及借出和归还状态。"""
    return {"size": pool.size(), "checkedout": pool.checkedout(),
            "checkedin": pool.checkedin(), "overflow": pool.overflow()}


@contextmanager
def observed_pool(password, **options):
    """创建带本轮唯一标记的 Engine，并在退出时释放原连接池。"""
    marker = "sqlalchemy_pool_" + uuid4().hex
    engine = connection_demo.create_lab_engine(password, application_name=marker, **options)
    try:
        yield engine, PoolTrace(engine), marker
    finally:
        engine.dispose()


def backend_pid(conn):
    """查询当前 SQLAlchemy Connection 对应的实际 PostgreSQL 后端。"""
    return conn.execute(text("SELECT pg_backend_pid()")).scalar_one()


def run_lazy_and_reuse(password):
    """验证首次连接按需建立，以及归还后再次借出的 PID 复用。"""
    with observed_pool(password, pool_size=1, max_overflow=0) as (engine, trace, marker):
        pool = engine.pool
        before = pool_state(pool)
        created_before = len(trace.events["connect"])
        with engine.connect() as conn:
            probe = conn.execute(text("SELECT 1")).scalar_one()
            first = backend_pid(conn)
            created_first = len(trace.events["connect"])
        after_first = pool_state(pool)
        checkins_first = tuple(trace.events["checkin"])
        with engine.connect() as conn:
            second = backend_pid(conn)
    return dict(marker=marker, before=before, created_before=created_before, probe=probe,
                first=first, second=second, created_first=created_first,
                after_first=after_first, checkins_first=checkins_first, **trace.report(pool))


def run_capacity_and_timeout(password):
    """占满两个基础槽和一个溢出槽，观察第四个请求超时及释放后恢复。"""
    with observed_pool(password, pool_size=2, max_overflow=1, pool_timeout=1) as (engine, trace, marker):
        pool = engine.pool
        with ExitStack() as stack:
            holders = [stack.enter_context(engine.connect()) for _ in range(3)]
            pids = [backend_pid(conn) for conn in holders]
            full = pool_state(pool)
            started = monotonic()
            try:
                with engine.connect():
                    raise AssertionError("连接池已满时第四次借出意外成功")
            except PoolTimeout as exc:
                waited = monotonic() - started
                timeout_type = type(exc)
            after_timeout = pool_state(pool)
            holders[0].close()
            with engine.connect() as conn:
                recovered_pid = backend_pid(conn)
                recovered_probe = conn.execute(text("SELECT 1")).scalar_one()
        returned = pool_state(pool)
        closed_before_dispose = tuple(trace.events["close"])
    return dict(marker=marker, pids=pids, full=full, timeout_type=timeout_type, waited=waited,
                after_timeout=after_timeout, recovered_pid=recovered_pid, recovered_probe=recovered_probe,
                returned=returned, closed_before_dispose=closed_before_dispose, **trace.report(pool))


def terminate_experiment_backend(engine, marker, pid, backend_start):
    """独立会话仅终止匹配本次实验身份且处于 idle 的物理连接。"""
    options = engine.url.translate_connect_args(username="user", database="dbname")
    with psycopg.connect(**options, connect_timeout=5, autocommit=True,
                         options="-c statement_timeout=5000") as observer:
        try:
            terminated = observer.execute("""
                SELECT pg_terminate_backend(pid, %s)
                FROM pg_stat_activity
                WHERE pid = %s AND backend_start = %s AND application_name = %s
                  AND usename = current_user AND datname = current_database()
                  AND state = 'idle' AND pid <> pg_backend_pid()
            """, (3000, pid, backend_start, marker)).fetchone()
        except errors.InsufficientPrivilege as exc:
            raise RuntimeError("实验账号无权终止本次创建的连接，SQLSTATE 42501") from exc
        if terminated != (True,):
            raise RuntimeError("未匹配到本轮空闲连接，或后端未在期限内停止")
        return not observer.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s AND backend_start = %s)",
            (pid, backend_start),
        ).fetchone()[0]


def run_pre_ping(password):
    """独立观察连接终止空闲池连接，验证借出阶段检测失效并建立新连接。"""
    with observed_pool(password, pool_size=1, max_overflow=0, pool_pre_ping=True) as (engine, trace, marker):
        pool = engine.pool
        with engine.connect() as conn:
            old_pid, backend_start = conn.execute(text(
                "SELECT pid, backend_start FROM pg_stat_activity WHERE pid = pg_backend_pid()"
            )).one()
        before_replace = pool_state(pool)
        old_absent = terminate_experiment_backend(engine, marker, old_pid, backend_start)
        if not old_absent:
            raise RuntimeError("终止后仍能观察到旧实验后端")
        with engine.connect() as conn:
            probe = conn.execute(text("SELECT 1")).scalar_one()
            new_pid = backend_pid(conn)
    return dict(marker=marker, old_pid=old_pid, old_absent_before_checkout=old_absent,
                before_replace=before_replace, new_pid=new_pid, probe=probe, **trace.report(pool))


def run_recycle(password):
    """让正在借出的连接超龄，验证归还后的下一次借出才发生回收。"""
    with observed_pool(password, pool_size=1, max_overflow=0, pool_recycle=1) as (engine, trace, marker):
        pool = engine.pool
        with engine.connect() as conn:
            old_pid = backend_pid(conn)
            started = monotonic()
            sleep(1.15)
            elapsed = monotonic() - started
            held_pid = backend_pid(conn)
            held_probe = conn.execute(text("SELECT 1")).scalar_one()
            closed_while_held = tuple(trace.events["close"])
        returned = pool_state(pool)
        closed_after_return = tuple(trace.events["close"])
        with engine.connect() as conn:
            new_pid = backend_pid(conn)
            probe = conn.execute(text("SELECT 1")).scalar_one()
    return dict(marker=marker, old_pid=old_pid, held_pid=held_pid, held_probe=held_probe,
                elapsed=elapsed, closed_while_held=closed_while_held, returned=returned,
                closed_after_return=closed_after_return, new_pid=new_pid, probe=probe, **trace.report(pool))


def main():
    """运行六项观察并输出实际 PID、事件及公开状态。"""
    password = connection_demo.read_password()
    for label, run in [("1-2 lazy and reuse", run_lazy_and_reuse),
                       ("3-4 capacity and timeout", run_capacity_and_timeout),
                       ("5 pre_ping", run_pre_ping), ("6 recycle", run_recycle)]:
        print(label, run(password), flush=True)


if __name__ == "__main__":
    main()
