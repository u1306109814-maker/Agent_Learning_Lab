"""断言真实 PostgreSQL 中多进程提交结果、回滚和锁隔离。"""

import pytest


@pytest.fixture
def business_demo(demos):
    """沿用集成测试开关与实验目录导入路径。"""
    import business_concurrency_demo

    return business_concurrency_demo


def check_cleanup(demo, password, prefix):
    """用新连接确认该组的三张表均已删除。"""
    with demo.transaction(password) as conn:
        for name in demo.table_names(prefix):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{name}",)).fetchone() == (None,)


@pytest.mark.parametrize(("kind", "processes", "expected", "budget", "count", "approval", "codes"), [
    ("budget", 10, {"reserved": 3, "insufficient_budget": 7}, 0, 3, "approved", {}),
    ("duplicate", 10, {"reserved": 1, "duplicate": 9}, 2, 1, "approved", {"23505": 9}),
    ("approval", 4, {"claimed": 1, "not_claimed": 3}, 3, 0, "executing", {}),
])
def test_process_races(business_demo, postgres_password, kind, processes, expected,
                       budget, count, approval, codes):
    """核对独立操作系统进程和数据库连接、结果分类与已提交数据。"""
    result = business_demo.run_race(postgres_password, kind)
    assert {number for number, _, _ in result["participants"]} == set(range(processes))
    assert len({pid for _, pid, _ in result["participants"]}) == processes
    assert len({backend for _, _, backend in result["participants"]}) == processes
    assert result["outcomes"] == expected
    assert result["sqlstates"] == codes
    final = result["final"]
    assert final["budgets"] == {"T001": budget, "T002": 3}
    assert final["approvals"] == {"A001": approval}
    assert len(final["calls"]) == count
    assert len({call_id for _, call_id, _ in final["calls"]}) == count
    assert all(task == "T001" and status == "reserved" for task, _, status in final["calls"])
    if kind == "duplicate":
        assert final["calls"] == [("T001", "same", "reserved")]
    check_cleanup(business_demo, postgres_password, result["prefix"])


@pytest.mark.parametrize(("case", "outcome", "sqlstate"), [
    ("success", "reserved", None),
    ("insufficient", "insufficient_budget", None),
    ("duplicate", "duplicate", "23505"),
])
def test_joint_transaction(business_demo, postgres_password, case, outcome, sqlstate):
    """三项写入一起提交，预算不足和唯一键冲突均恢复原状态。"""
    result = business_demo.run_joint(postgres_password, case)
    assert (result["outcome"], result["sqlstate"]) == (outcome, sqlstate)
    assert result["before"]["approvals"] == {"A001": "approved"}
    if case == "success":
        assert result["final"] == {
            "budgets": {"T001": 2, "T002": 3},
            "approvals": {"A001": "executing"},
            "calls": [("T001", "joint", "reserved")],
        }
    else:
        assert result["final"] == result["before"]
        assert result["before"]["budgets"]["T001"] == (0 if case == "insufficient" else 2)
        assert result["before"]["calls"] == ([] if case == "insufficient" else [("T001", "joint", "reserved")])
    check_cleanup(business_demo, postgres_password, result["prefix"])


def test_independent_task_updates(business_demo, postgres_password):
    """当 T001 的同任务子进程确实被阻塞时，另一进程可先提交 T002。"""
    result = business_demo.run_independent_tasks(postgres_password)
    first, second = (result["participants"][number] for number in (0, 1))
    assert first[0] != second[0]
    assert len({first[1], second[1], result["holder_pid"]}) == 3
    assert result["waiter_pid"] == first[1]
    assert result["holder_pid"] in result["blockers"]
    assert result["results"] == ((1, "reserved", None), (0, "reserved", None))
    assert result["before_release"]["budgets"] == {"T001": 3, "T002": 2}
    assert result["before_release"]["calls"] == [("T002", "independent", "reserved")]
    assert result["final"]["budgets"] == {"T001": 2, "T002": 2}
    assert result["final"]["calls"] == [("T001", "blocked", "reserved"), ("T002", "independent", "reserved")]
    check_cleanup(business_demo, postgres_password, result["prefix"])
