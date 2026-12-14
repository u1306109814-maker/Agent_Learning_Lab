"""断言 PostgreSQL 三种隔离级别的快照与实际提交结果。"""

import pytest
from psycopg import IsolationLevel


@pytest.fixture
def isolation_demo(demos):
    """沿用集成测试开关及现有实验模块的导入路径。"""
    import isolation_demo

    return isolation_demo


@pytest.mark.parametrize(("level", "name", "expected_second"), [
    (IsolationLevel.READ_COMMITTED, "read committed", (4, 3)),
    (IsolationLevel.REPEATABLE_READ, "repeatable read", (5, 2)),
])
def test_snapshot(isolation_demo, postgres_password, level, name, expected_second):
    """对照事务内两次读取及新连接的提交后快照。"""
    result = isolation_demo.run_snapshot(postgres_password, level)
    assert result.isolation == name
    assert result.first == (5, 2)
    assert result.second == expected_second
    assert result.final == (4, 3)


@pytest.mark.parametrize(("level", "name", "failed_count"), [
    (IsolationLevel.REPEATABLE_READ, "repeatable read", 0),
    (IsolationLevel.SERIALIZABLE, "serializable", 1),
])
def test_concurrent_task_limit(isolation_demo, postgres_password, level, name, failed_count):
    """确认两笔事务都看到 2 条任务，并核对真实 40001 与持久化任务集合。"""
    result = isolation_demo.run_task_limit(postgres_password, level)
    assert all(worker.isolation == name and worker.count == 2 for worker in result.workers)
    failed = [worker for worker in result.workers if worker.sqlstate is not None]
    assert len(failed) == failed_count
    assert all(worker.sqlstate == "40001" and worker.failed_at in {"INSERT", "COMMIT"} for worker in failed)
    committed = [worker.task_id for worker in result.workers if worker.sqlstate is None]
    assert result.final_tasks == ("T001", "T002", *committed)
    assert len(result.final_tasks) == 4 - failed_count
    with isolation_demo.transaction(postgres_password) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"public.{result.table_name}",)).fetchone() == (None,)
