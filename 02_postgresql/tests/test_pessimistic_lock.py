"""在真实 PostgreSQL 中断言提前加锁和任务领取结果。"""

import pytest


@pytest.fixture
def pessimistic_demo(demos):
    """复用现有实验模块导入路径和集成测试开关。"""
    import pessimistic_lock_demo

    return pessimistic_lock_demo


def test_select_for_update(pessimistic_demo, postgres_password):
    """确认 A 只锁行时，普通读和不同行写入都能完成，同一行写入等待。"""
    result = pessimistic_demo.run_early_lock(postgres_password)
    assert result.isolation == "read committed"
    assert result.locked_budget == result.visible_budget == 5
    assert result.committed_t002 == 7
    assert result.waiter_pid != result.holder_pid
    assert result.holder_pid in result.blockers
    assert result.resumed_t001 == 4
    assert result.final_budgets == {"T001": 4, "T002": 7}
    with pessimistic_demo.transaction(postgres_password) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"public.{result.table_name}",)).fetchone() == (None,)


def test_skip_locked_claims(pessimistic_demo, postgres_password):
    """从第三方连接核对 B 提前提交，以及两个事务最终领取不同任务。"""
    result = pessimistic_demo.run_skip_locked(postgres_password)
    assert (result.worker_a_task, result.worker_b_task) == ("T001", "T002")
    assert result.before_a_commit == {
        "T001": "pending", "T002": "running", "T003": "pending", "T004": "pending"
    }
    assert result.final_statuses == {
        "T001": "running", "T002": "running", "T003": "pending", "T004": "pending"
    }
    with pessimistic_demo.transaction(postgres_password) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"public.{result.table_name}",)).fetchone() == (None,)
