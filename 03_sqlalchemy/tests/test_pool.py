"""断言真实 PostgreSQL 的建连、回池、容量、超时及失效恢复。"""

from importlib import import_module
from pathlib import Path

import pytest
from sqlalchemy.exc import TimeoutError as PoolTimeout


@pytest.fixture
def pool_demo(monkeypatch, postgres_password):
    """通过集成测试开关后加载连接池演示。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_sqlalchemy.pool_demo")


def assert_disposed(result):
    """比对实际物理连接关闭标志和原池最终状态。"""
    assert result["disposed_pool"]["checkedout"] == result["disposed_pool"]["checkedin"] == 0
    assert sorted(result["events"]["connect"]) == result["closed_pids"]


def test_lazy_connect_and_reuse(pool_demo, postgres_password):
    """创建 Engine 时无连接，首次借出建连，归还后复用同一后端。"""
    result = pool_demo.run_lazy_and_reuse(postgres_password)
    assert result["before"]["checkedout"] == result["before"]["checkedin"] == 0
    assert result["created_before"] == 0
    assert result["created_first"] == result["probe"] == 1
    first = result["first"]
    assert first == result["second"]
    assert result["after_first"] == {"size": 1, "checkedout": 0, "checkedin": 1, "overflow": 0}
    assert result["checkins_first"] == (first,)
    assert result["events"]["connect"] == [first]
    assert result["events"]["checkout"] == result["events"]["checkin"] == [first, first]
    assert result["events"]["close"] == [first]
    assert_disposed(result)


def test_capacity_timeout_and_recovery(pool_demo, postgres_password):
    """占满三条连接后第四次超时，归还后可继续借出且池内最多保留两条。"""
    result = pool_demo.run_capacity_and_timeout(postgres_password)
    assert len(set(result["pids"])) == 3
    assert result["full"] == {"size": 2, "checkedout": 3, "checkedin": 0, "overflow": 1}
    assert result["timeout_type"] is PoolTimeout
    assert result["waited"] >= 0.8
    assert result["after_timeout"] == result["full"]
    assert result["recovered_pid"] == result["pids"][0]
    assert result["recovered_probe"] == 1
    assert result["returned"] == {"size": 2, "checkedout": 0, "checkedin": 2, "overflow": 0}
    assert len(result["closed_before_dispose"]) == 1
    assert set(result["closed_before_dispose"]) <= set(result["pids"])
    assert len(result["events"]["connect"]) == 3
    assert_disposed(result)


def test_pre_ping_replaces_terminated_backend(pool_demo, postgres_password):
    """外部确认旧后端消失，借出时出现 invalidate 并获得新的有效后端。"""
    result = pool_demo.run_pre_ping(postgres_password)
    old, new = result["old_pid"], result["new_pid"]
    assert result["before_replace"]["checkedin"] == 1
    assert result["old_absent_before_checkout"] is True
    assert old != new
    assert result["probe"] == 1
    assert result["events"]["invalidate"] == [old]
    assert result["events"]["connect"] == result["events"]["checkout"] == [old, new]
    assert result["events"]["close"] == [old, new]
    assert_disposed(result)


def test_recycle_only_when_checked_out_again(pool_demo, postgres_password):
    """超过回收阈值后，已借出的连接可用，归还后再次借出才被替换。"""
    result = pool_demo.run_recycle(postgres_password)
    old, new = result["old_pid"], result["new_pid"]
    assert result["elapsed"] >= 1
    assert result["held_pid"] == old
    assert result["held_probe"] == result["probe"] == 1
    assert result["closed_while_held"] == result["closed_after_return"] == ()
    assert result["returned"]["checkedin"] == 1
    assert old != new
    assert result["events"]["connect"] == result["events"]["checkout"] == [old, new]
    assert result["events"]["close"] == [old, new]
    assert result["events"]["invalidate"] == []
    assert_disposed(result)
