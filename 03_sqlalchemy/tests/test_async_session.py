"""使用真实 PostgreSQL 验证 AsyncSession；每个 pytest 入口拥有独立事件循环。"""

import json
from importlib import import_module
from pathlib import Path

import pytest
from sqlalchemy.exc import MissingGreenlet
from sqlalchemy.orm.exc import DetachedInstanceError


@pytest.fixture
def run(postgres_password, monkeypatch):
    """沿用开关及密码夹具，逐项核对归还连接和原池释放。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("03_sqlalchemy.async_session_demo")

    def execute(name):
        experiment = getattr(demo, name) if isinstance(name, str) else name
        result, resources, _ = demo.run_experiment(postgres_password, experiment)
        assert resources == (0, 0, 0)
        return result

    return execute


def test_async_driver_and_pool_reuse(run):
    result = run("connections")
    probe, database, pid = result["probe"]
    assert (probe, database) == (1, "agent_lab")
    assert result["psycopg_async"] is True
    assert result["task"] == ("T001", 5)
    assert result["pid"] == pid and result["reused"]
    assert result["checked_out"] == (0, 0)


def test_crud_in_independent_sessions(run):
    result = run("crud")
    assert result["created"] == ("T002", "pending", 8)
    assert result["pending"] == ["T002"]
    assert result["updated"] == "completed"
    assert result["deleted"] is True
    assert result["original"] == "running"
    assert result["writes"] == ["INSERT", "UPDATE", "DELETE"]


def test_transactions_and_atomic_reservation(run, monkeypatch):
    result = run("transactions")
    original = [("read", "reserved")]
    assert result["inside"] == 4
    assert result["close"] == (5, original)
    assert result["commit"] == (4, original)
    # 预算 3 来自失败事务的 UPDATE RETURNING，独立查询应看到回滚后的 4。
    assert result["rejection"][1] == 3
    assert result["rollback"] == (4, original)
    assert result["remaining"] == 3
    assert result["reserved"] == (3, [("inspect", "reserved"), *original])
    assert result["writes"] == (["UPDATE"], ["UPDATE", "INSERT"])

    demo = import_module("03_sqlalchemy.async_session_demo")
    verify = demo.orm.verify_schema_removed
    removed = []
    pools = []

    def verify_removal(password, schema):
        verify(password, schema)
        removed.append(schema)

    class ExperimentFailed(Exception):
        pass

    async def fail(factory, engine):
        pools.append(engine.pool)
        async with factory.begin() as session:
            assert await session.scalar(demo.BUDGET) == 5
            raise ExperimentFailed()

    monkeypatch.setattr(demo.orm, "verify_schema_removed", verify_removal)
    with pytest.raises(ExperimentFailed):
        run(fail)
    assert len(removed) == 1
    assert len(pools) == 1
    assert pools[0].checkedout() == pools[0].checkedin() == 0


def test_implicit_io_and_detachment(run):
    result = run("implicit_io")
    assert result["lazy_before"] == (True, True)
    assert result["lazy_error"] is MissingGreenlet
    assert result["expired_before"] == (True, True)
    assert result["expired_error"] is MissingGreenlet
    assert result["loaded"] == (True, 5, [])
    assert result["detached_before"] == (True, True)
    assert result["detached_error"] is DetachedInstanceError


def test_explicit_relationship_and_scalar_loading(run):
    result = run("loading")
    assert result["eager"] == (True, ["read"], ["SELECT", "SELECT"], [])
    assert result["refresh"] == (True, True, ["read"], ["SELECT", "SELECT"], [])
    assert result["scalar"] == (5, 3, ["SELECT"])


def test_plain_detail_after_close(run):
    data, encoded, missing, checked_out, query, outside = run("export_detail")
    assert type(data) is dict
    assert data == json.loads(encoded) == {
        "task_id": "T001", "status": "running", "remaining_budget": 5,
        "tool_calls": [{"tool_call_id": "read", "status": "reserved"}],
    }
    assert missing is None
    assert checked_out == 0
    assert query == ["SELECT", "SELECT"]
    assert outside == []
