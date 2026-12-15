"""使用真实 Redis 验证五种数据类型和异常后的键隔离清理。"""

import asyncio
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import pytest
from redis.asyncio import Redis


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_redis.data_types_demo")


def test_string_state_counter_and_delete(demo):
    result = asyncio.run(demo.string_demo())
    assert result == {
        "set": True, "status": "running", "increments": (1, 2),
        "decremented": 1, "counter": "1", "exists_before": 2, "deleted": 2, "exists_after": 0,
    }


def test_hash_update_only_changes_temperature(demo):
    result = asyncio.run(demo.hash_demo())
    original = {"temperature": "38.5", "voltage": "3.30", "status": "online", "firmware": "1.2.0"}
    updated = {**original, "temperature": "41.2"}
    assert (result["added"], result["new_fields"], result["temperature"]) == (4, 0, "41.2")
    assert result["original"] == original
    assert result["updated"] == updated
    assert (result["deleted"], result["firmware_exists"]) == (1, False)
    assert result["final"] == {field: value for field, value in updated.items() if field != "firmware"}


def test_list_insertion_and_removal_order(demo):
    result = asyncio.run(demo.list_demo())
    assert (result["rpush_length"], result["lpush_length"], result["length"]) == (2, 3, 3)
    assert result["queued"] == ["T001", "T002", "T003"]
    assert (result["lpop"], result["rpop"]) == ("T001", "T003")
    assert (result["remaining"], result["remaining_length"]) == (["T002"], 1)


def test_set_duplicate_does_not_add_member(demo):
    result = asyncio.run(demo.set_demo())
    assert (result["added"], result["duplicate_added"]) == (2, 0)
    assert (result["members"], result["count"]) == (["T001", "T002"], 2)
    assert (result["contains_before"], result["removed"], result["contains_after"]) == (1, 1, 0)
    assert (result["remaining"], result["remaining_count"]) == (["T002"], 1)


def test_sorted_set_priority_and_rank(demo):
    result = asyncio.run(demo.sorted_set_demo())
    assert result["added"] == 3
    assert result["ascending"] == [("T001", 10.0), ("T003", 20.0), ("T002", 30.0)]
    assert result["descending"] == [("T002", 30.0), ("T003", 20.0), ("T001", 10.0)]
    assert (result["top_score"], result["ascending_rank"], result["removed"]) == (30.0, 2, 1)
    assert result["remaining"] == ["T003", "T001"]


def test_error_path_cleans_only_its_own_keys(demo):
    class InjectedError(Exception):
        pass

    async def verify():
        other_key = f"{demo.KEY_PREFIX}{uuid4().hex}:other"
        async with Redis.from_url(
            demo.REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5,
        ) as observer:
            try:
                await observer.set(other_key, "retained")
                with pytest.raises(InjectedError):
                    async with demo.isolated_keys("status", "device") as (client, keys):
                        await client.set(keys[0], "running")
                        await client.hset(keys[1], "status", "online")
                        assert await observer.exists(*keys) == 2
                        raise InjectedError()
                assert await observer.exists(*keys) == 0
                assert await observer.get(other_key) == "retained"
            finally:
                await observer.delete(other_key)

    asyncio.run(verify())
