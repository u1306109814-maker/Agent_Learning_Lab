"""Redis 原子命令与 Lua 限流的本机真实集成测试。"""

import asyncio
from importlib import import_module
from pathlib import Path

import pytest
from redis.exceptions import ResponseError


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_redis.atomic_demo")


def test_concurrent_incr_has_no_lost_updates(demo):
    async def verify():
        async with demo.isolated_keys("incr") as (client, (key,)):
            replies, final = await demo.concurrent_incr(client, key)
            assert sorted(replies) == list(range(1, 101))
            assert final == 100

    asyncio.run(verify())


def test_lua_sets_ttl_on_first_increment(demo):
    async def verify():
        async with demo.isolated_keys("first") as (client, (key,)):
            assert await client.exists(key) == 0
            count, ttl = await demo.increment_with_ttl(client, key)
            assert count == 1 and 0 < ttl <= 60
            assert await client.get(key) == "1"
            assert await client.pexpiretime(key) > 0

    asyncio.run(verify())


def test_lua_subsequent_increment_keeps_existing_deadline(demo):
    async def verify():
        async with demo.isolated_keys("same_deadline") as (client, (key,)):
            await demo.increment_with_ttl(client, key)
            assert await client.expire(key, 5)
            old_deadline = await client.pexpiretime(key)
            count, ttl = await demo.increment_with_ttl(client, key)
            assert count == 2 and 0 <= ttl <= 5
            assert await client.pexpiretime(key) == old_deadline

    asyncio.run(verify())


def test_invalid_lua_parameters_leave_redis_counter_unchanged(demo):
    async def verify():
        async with demo.isolated_keys("invalid_window", "invalid_limit") as (client, (new_key, existing_key)):
            with pytest.raises(ResponseError, match="invalid window seconds"):
                await demo.check_limit(client, new_key, seconds=2**63)
            assert await client.exists(new_key) == 0

            first = await demo.check_limit(client, existing_key)
            deadline = await client.pexpiretime(existing_key)
            with pytest.raises(ResponseError, match="invalid request limit"):
                await client.eval(demo.LIMIT_SCRIPT, 1, existing_key, 60, "invalid")
            assert await client.get(existing_key) == str(first.count)
            assert await client.pexpiretime(existing_key) == deadline

    asyncio.run(verify())


def test_fixed_window_rejects_twenty_first_request(demo):
    async def verify():
        async with demo.isolated_keys("user:limit") as (client, (key,)):
            results = [await demo.check_limit(client, key) for _ in range(21)]
            assert [item.count for item in results] == list(range(1, 22))
            assert [item.allowed for item in results] == [True] * 20 + [False]
            assert all(0 < item.ttl <= 60 for item in results)
            assert await client.get(key) == "21"

    asyncio.run(verify())


def test_concurrent_limit_counts_every_request_and_allows_only_twenty(demo):
    async def verify():
        async with demo.isolated_keys("user:concurrent") as (client, (key,)):
            results = await demo.concurrent_limit(client, key, 50)
            assert sorted(item.count for item in results) == list(range(1, 51))
            assert sum(item.allowed for item in results) == 20
            assert sum(not item.allowed for item in results) == 30
            assert all(item.allowed == (item.count <= 20) and 0 < item.ttl <= 60 for item in results)
            assert await client.get(key) == "50"

    asyncio.run(verify())


def test_user_windows_are_independent(demo):
    async def verify():
        async with demo.isolated_keys("user:A", "user:B") as (client, (first, second)):
            a1 = await demo.check_limit(client, first, limit=1)
            a2 = await demo.check_limit(client, first, limit=1)
            b1 = await demo.check_limit(client, second, limit=1)
            assert (a1.count, a1.allowed) == (1, True)
            assert (a2.count, a2.allowed) == (2, False)
            assert (b1.count, b1.allowed) == (1, True)
            assert await client.mget(first, second) == ["2", "1"]

    asyncio.run(verify())


def test_expiry_opens_a_fresh_window(demo):
    async def verify():
        async with demo.isolated_keys("user:expiry") as (client, (key,)):
            before = await demo.check_limit(client, key, seconds=1, limit=1)
            assert (before.count, before.allowed, before.ttl) == (1, True, 1)
            assert await demo.wait_for_expiry(client, key) == -2
            after = await demo.check_limit(client, key, seconds=1, limit=1)
            assert (after.count, after.allowed, after.ttl) == (1, True, 1)

    asyncio.run(verify())
