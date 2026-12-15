"""使用本机真实 Redis 验证池行为及服务端连接状态。"""

import asyncio
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_redis.pool_demo")


def test_sequential_operations_reuse_connection(demo):
    result = asyncio.run(demo.reuse_connection())
    assert len(result["ids"]) == 3 and len(set(result["ids"])) == 1
    assert result["value"] == "pool-demo"
    assert result["key_removed"] is True


def test_capacity_and_exhaustion_are_local_to_pool(demo):
    result = asyncio.run(demo.capacity_and_recovery())
    assert len(result["server_pool_ids"]) == 2
    assert set(result["server_pool_ids"]) == set(result["held_ids"])
    assert result["error"] == "MaxConnectionsError"
    assert result["observer_ping"] is True


def test_released_connection_is_reused(demo):
    result = asyncio.run(demo.capacity_and_recovery())
    assert result["recovered_id"] in result["held_ids"]
    assert result["recovered_ping"] is True


def test_client_and_pool_ownership(demo):
    result = asyncio.run(demo.client_lifecycle())
    assert result["owned_visible_before_close"] is True
    assert len(set(result["shared_ids"])) == 1
    assert result["external_visible_after_client_close"] is True
    assert result["remaining_after_close"] == []
