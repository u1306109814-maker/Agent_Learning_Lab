"""在真实 Redis 上验证 SET NX PX、锁过期及安全释放。"""

import asyncio
from importlib import import_module
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_redis.lock_demo")


def test_acquire_stores_token_with_millisecond_ttl_and_releases(demo):
    async def verify():
        async with demo.contenders(5000) as (client, (lock,)):
            assert lock.key.startswith("lock:diagnosis:agent_lab:")
            assert await lock.acquire() is True
            assert lock.token is not None and await client.get(lock.key) == lock.token
            assert 0 < await client.pttl(lock.key) <= 5000
            assert await lock.release() == 1
            assert await client.exists(lock.key) == 0

    asyncio.run(verify())


def test_held_lock_blocks_other_holder_until_release(demo):
    assert asyncio.run(demo.basic_demo()) == (True, False, 1, True, 1)


def test_only_one_of_ten_contenders_can_acquire(demo):
    assert asyncio.run(demo.contention_demo()) == (1, 9, 1, True)


def test_mismatched_token_leaves_current_owner(demo):
    async def verify():
        async with demo.contenders(5000) as (client, (owner,)):
            assert await owner.acquire()
            assert await client.eval(demo.RELEASE_SCRIPT, 1, owner.key, uuid4().hex) == 0
            assert await client.get(owner.key) == owner.token
            assert await owner.release() == 1

    asyncio.run(verify())


def test_key_expires_and_can_be_acquired_with_a_new_token(demo):
    async def verify():
        async with demo.contenders(500, 5000) as (client, (old, new)):
            assert await old.acquire()
            old_token = old.token
            assert await demo.wait_for_expiry(client, old.key) == -2
            assert await old.release() == 0
            assert await new.acquire()
            assert old_token is not None and new.token is not None and new.token != old_token
            assert await client.get(new.key) == new.token

    asyncio.run(verify())


def test_stale_owner_cannot_delete_replacement_lock(demo):
    result = asyncio.run(demo.expiry_demo())
    assert result["old_acquired"] and 0 < result["initial_ttl_ms"] <= 500
    assert result["expired_pttl"] == -2
    assert result["new_acquired"] and result["token_changed"]
    assert result["old_release"] == 0
    assert result["new_lock_kept"] and result["new_release"] == 1


def test_work_exception_propagates_and_releases_lock(demo):
    async def verify():
        async with demo.contenders(5000, 5000) as (client, (first, second)):
            with pytest.raises(demo.InjectedFailure, match="持锁工作失败"):
                await demo.fail_while_holding(first)
            assert await client.exists(first.key) == 0
            assert await second.acquire()

    asyncio.run(verify())
