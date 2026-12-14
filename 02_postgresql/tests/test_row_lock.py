"""对真实 PostgreSQL 的事务结果及后端阻塞关系进行断言。"""

from uuid import uuid4

import pytest


@pytest.fixture
def row_lock_demo(demos):
    """复用已有实验模块的导入路径和 PostgreSQL 测试开关。"""
    import row_lock_demo

    return row_lock_demo


def test_read_committed_row_locks(row_lock_demo, postgres_password):
    """验证旧版本可读、不同行可写、同一行锁等待及最终提交结果。"""
    result = row_lock_demo.run_demo(postgres_password)
    assert result.isolation == "read committed"
    assert result.uncommitted_t001 == 4
    assert result.visible_t001 == 5
    assert result.committed_t002 == 7
    assert result.holder_pid != result.waiter_pid
    assert result.holder_pid in result.blockers
    assert result.resumed_t001 == 3
    assert result.final_budgets == {"T001": 3, "T002": 7}
    with row_lock_demo.transaction(postgres_password) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"public.{result.table_name}",)).fetchone() == (None,)


def test_cleanup_when_blocked(row_lock_demo, postgres_password, monkeypatch):
    """确认已发生阻塞后注入异常，验证调用方能收到异常且实验表已清理。"""
    table_id = uuid4()
    monkeypatch.setattr(row_lock_demo, "uuid4", lambda: table_id)
    wait_for_blocker = row_lock_demo.wait_for_blocker

    def stop_after_observation(observer, waiter_pid, holder_pid, pending):
        """在确认后台事务正在等待锁时中断事务 A。"""
        wait_for_blocker(observer, waiter_pid, holder_pid, pending)
        raise RuntimeError("模拟锁等待观测后中断")

    monkeypatch.setattr(row_lock_demo, "wait_for_blocker", stop_after_observation)
    with pytest.raises(RuntimeError, match="模拟锁等待观测后中断"):
        row_lock_demo.run_demo(postgres_password)
    with row_lock_demo.transaction(postgres_password) as conn:
        name = f"public.row_lock_demo_{table_id.hex}"
        assert conn.execute("SELECT to_regclass(%s)", (name,)).fetchone() == (None,)
