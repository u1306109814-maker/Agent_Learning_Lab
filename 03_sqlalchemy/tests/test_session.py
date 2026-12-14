"""通过真实 PostgreSQL 的返回值、对象状态和 SQL 事件验收同步 Session。"""

import json
from importlib import import_module
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError, PendingRollbackError
from sqlalchemy.orm.exc import DetachedInstanceError


@pytest.fixture
def lab(postgres_password, monkeypatch):
    """复用集成开关、连接工厂和 UUID Schema，每项实验单独核对池的释放。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("03_sqlalchemy.session_demo")
    with demo.session_lab(postgres_password) as (factory, _):
        with factory() as probe:
            pool = probe.get_bind().pool
        yield demo, factory
        assert pool.checkedout() == 0
        assert pool.checkedin() >= 1
    assert pool.checkedout() == pool.checkedin() == 0


def test_transaction_boundaries(lab):
    demo, factory = lab
    result = demo.transactions(factory)
    # 对照独立 Session 的读数、写对象是否脱离、借出的连接数。
    assert result["uncommitted"] == 4
    assert result["close"] == (5, True, 0)
    assert result["commit"] == (3, True, 0)
    assert result["begin"] == (2, True, 0)
    assert result["before_error"] == (1, ["UPDATE", "SELECT"])
    assert result["error"] == (2, True, 0)
    assert demo.read_budget(factory) == 2


def test_flush_visibility(lab):
    demo, factory = lab
    result = demo.visibility(factory)
    assert result["isolation"] == ("READ COMMITTED", "READ COMMITTED")
    for action, final in (("rollback", 5), ("commit", 4)):
        assigned, flushed, own, other, after, sql = result[action]
        assert assigned == []
        assert flushed == ["UPDATE"]
        assert (own, other, after) == (4, 5, final)
        assert sql == ["UPDATE", "SELECT", "SELECT", "SELECT"]
    assert demo.read_budget(factory) == 4


def test_autoflush_order(lab):
    demo, factory = lab
    result = demo.autoflush(factory)
    assert result["default"] == (["UPDATE", "SELECT"], 4, 5)
    assert result["disabled"] == (["SELECT"], 5, ["SELECT", "UPDATE"], 4)


def test_failed_autoflush_requires_rollback(lab):
    demo, factory = lab
    failure, blocked, sql, refreshed, own, other = demo.recover(factory)
    assert failure == (IntegrityError, "23514", "ck_diagnosis_tasks_budget")
    assert blocked is PendingRollbackError
    assert sql == ["SELECT"]
    assert (refreshed, own, other) == (5, 5, 5)


def test_identity_map_and_refresh(lab):
    demo, factory = lab
    result = demo.identity(factory)
    assert result["isolation"] == "READ COMMITTED"
    assert result["same"] and result["distinct"]
    assert result["budgets"] == (5, 5, 3)
    assert result["sql"] == (["SELECT"], [], [], ["SELECT"])
    assert demo.read_budget(factory) == 3


def test_object_states_and_database_visibility(lab):
    demo, factory = lab
    # 布尔值表示独立 Session 在该时刻是否能从数据库读到 T002。
    assert demo.lifecycle(factory) == {
        "new": ("transient", False),
        "add": ("pending", False),
        "flush": ("persistent", False),
        "commit": ("persistent", True),
        "close": ("detached", True),
        "delete_flush": ("deleted", True),
        "delete_rollback": ("persistent", True),
        "delete_commit": ("detached", False),
    }


def test_expiration_detachment_and_export(lab):
    demo, factory = lab
    result = demo.expiration(factory)
    assert result["reload"] == (True, 5, ["SELECT"])
    assert result["expired_detached"] is DetachedInstanceError
    assert result["lazy"] == (5, True, DetachedInstanceError)
    assert result["eager"] == (["read"], ["SELECT", "SELECT"], [])
    data, encoded, sql = result["export"]
    assert data == json.loads(encoded) == {
        "task_id": "T001", "status": "running", "remaining_budget": 5,
        "tool_calls": [{"tool_call_id": "read", "status": "reserved"}],
    }
    assert sql == []
