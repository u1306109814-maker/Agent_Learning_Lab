"""通过 Redis 服务端连接 ID 验证异步连接池行为。"""

import asyncio
from time import perf_counter
from uuid import uuid4

from redis.asyncio import ConnectionPool, Redis
from redis.exceptions import MaxConnectionsError

if __package__:
    from .connection_demo import REDIS_URL
else:
    from connection_demo import REDIS_URL

OPTIONS = {"decode_responses": True, "socket_connect_timeout": 5, "socket_timeout": 5}


async def reuse_connection():
    key = f"agent_lab:pool_test:{uuid4().hex}"
    async with Redis.from_url(REDIS_URL, **OPTIONS) as client:
        first = await client.client_id()
        created = False
        try:
            # TTL 是异常情况下的兜底，正常路径会主动删除。
            created = await client.set(key, "pool-demo", ex=60, nx=True) is True
            value = await client.get(key) if created else None
            ids = (first, await client.client_id(), await client.client_id())
        finally:
            if created:
                await client.delete(key)
        return {"ids": ids, "value": value, "key_removed": await client.get(key) is None}


async def capacity_and_recovery():
    name = f"agent_lab_pool_{uuid4().hex}"
    async with Redis.from_url(REDIS_URL, max_connections=2, client_name=name, **OPTIONS) as client:
        async with Redis.from_url(REDIS_URL, **OPTIONS) as observer:
            # 两个独占客户端分别借用同一个池的连接并保持借用。
            async with client.client() as first, client.client() as second:
                async with asyncio.TaskGroup() as tasks:
                    first_id = tasks.create_task(first.client_id())
                    second_id = tasks.create_task(second.client_id())
                held = first_id.result(), second_id.result()
                started = perf_counter()
                try:
                    async with asyncio.timeout(2):
                        await client.ping()
                except MaxConnectionsError as exc:
                    exhaustion = type(exc).__name__
                    rejected_ms = (perf_counter() - started) * 1000
                else:
                    raise AssertionError("连接全部借用时第三个请求意外成功")
                server_ids = sorted(
                    int(entry["id"]) for entry in await observer.client_list()
                    if entry["name"] == name
                )
                server_alive = await observer.ping()
            reused = await client.client_id()
            return {
                "held_ids": held,
                "server_pool_ids": server_ids,
                "error": exhaustion,
                "rejected_ms": round(rejected_ms, 3),
                "observer_ping": server_alive,
                "recovered_id": reused,
                "recovered_ping": await client.ping(),
            }


async def wait_for_disconnect(observer, connection_id):
    """服务端可能稍晚观察到 TCP 关闭，用限时查询等待该 ID 消失。"""
    async with asyncio.timeout(2):
        while await observer.client_list(client_id=[connection_id]):
            await asyncio.sleep(0.01)


async def client_lifecycle():
    async with Redis.from_url(REDIS_URL, **OPTIONS) as observer:
        owned = Redis.from_url(REDIS_URL, **OPTIONS)
        try:
            owned_id = await owned.client_id()
            owned_visible = bool(await observer.client_list(client_id=[owned_id]))
        finally:
            await owned.aclose()
        await wait_for_disconnect(observer, owned_id)

        pool = ConnectionPool.from_url(REDIS_URL, **OPTIONS)
        try:
            async with Redis(connection_pool=pool) as first:
                shared_id = await first.client_id()
            async with Redis(connection_pool=pool) as second:
                shared_reused_id = await second.client_id()
            external_visible = bool(await observer.client_list(client_id=[shared_id]))
        finally:
            # 外部池只有这一个关闭者，两个借用客户端先退出。
            await pool.aclose()
        await wait_for_disconnect(observer, shared_id)
        await wait_for_disconnect(observer, shared_reused_id)
        remaining = await observer.client_list(client_id=[owned_id, shared_id, shared_reused_id])
        return {
            "owned_id": owned_id,
            "owned_visible_before_close": owned_visible,
            "shared_ids": (shared_id, shared_reused_id),
            "external_visible_after_client_close": external_visible,
            "remaining_after_close": remaining,
        }


async def main():
    reuse = await reuse_connection()
    capacity = await capacity_and_recovery()
    lifecycle = await client_lifecycle()
    assert len(set(reuse["ids"])) == 1 and reuse["value"] == "pool-demo" and reuse["key_removed"]
    assert len(capacity["server_pool_ids"]) == 2
    assert set(capacity["server_pool_ids"]) == set(capacity["held_ids"])
    assert capacity["observer_ping"] is True and capacity["recovered_ping"] is True
    assert capacity["recovered_id"] in capacity["held_ids"]
    assert lifecycle["owned_visible_before_close"] and lifecycle["external_visible_after_client_close"]
    assert len(set(lifecycle["shared_ids"])) == 1 and not lifecycle["remaining_after_close"]
    print("连接复用", reuse)
    print("容量、耗尽及恢复", capacity)
    print("客户端与连接池关闭", lifecycle)
    print("多 Worker 容量", "4 × 10 = 40")


if __name__ == "__main__":
    asyncio.run(main())
