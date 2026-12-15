"""在本机 Redis 上演示五种数据类型，以 UUID 隔离实验键。"""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

from redis.asyncio import Redis

if __package__:
    from .connection_demo import REDIS_URL
else:
    from connection_demo import REDIS_URL

KEY_PREFIX = "agent_lab:data_types:"


@asynccontextmanager
async def isolated_keys(*names: str):
    """登记本次实验的完整键名，退出时仅删除这些键并关闭连接。"""
    prefix = f"{KEY_PREFIX}{uuid4().hex}:"
    keys = tuple(prefix + name for name in names)
    client = Redis.from_url(
        REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5,
    )
    try:
        yield client, keys
    finally:
        try:
            await client.delete(*keys)
        finally:
            await client.aclose()


async def string_demo():
    async with isolated_keys("task:T001:status", "task:T001:visits") as (client, (status, visits)):
        status_set = await client.set(status, "running")
        current = await client.get(status)
        await client.set(visits, "0")
        increments = (await client.incr(visits), await client.incr(visits))
        decreased = await client.decr(visits)
        counter = await client.get(visits)
        exists_before = await client.exists(status, visits)
        deleted = await client.delete(status, visits)
        exists_after = await client.exists(status, visits)
        return {
            "set": status_set, "status": current, "increments": increments,
            "decremented": decreased, "counter": counter,
            "exists_before": exists_before, "deleted": deleted, "exists_after": exists_after,
        }


async def hash_demo():
    async with isolated_keys("device:T001") as (client, (key,)):
        added = await client.hset(key, mapping={
            "temperature": "38.5", "voltage": "3.30", "status": "online", "firmware": "1.2.0",
        })
        original = await client.hgetall(key)
        # HSET 返回新增字段数。更新已有字段成功时，这里的返回值是 0。
        new_fields = await client.hset(key, "temperature", "41.2")
        temperature = await client.hget(key, "temperature")
        updated = await client.hgetall(key)
        deleted = await client.hdel(key, "firmware")
        return {
            "added": added, "original": original, "new_fields": new_fields,
            "temperature": temperature, "updated": updated, "deleted": deleted,
            "firmware_exists": await client.hexists(key, "firmware"),
            "final": await client.hgetall(key),
        }


async def list_demo():
    async with isolated_keys("diagnosis_queue") as (client, (key,)):
        tail_length = await client.rpush(key, "T002", "T003")
        head_length = await client.lpush(key, "T001")
        queued = await client.lrange(key, 0, -1)
        length = await client.llen(key)
        first = await client.lpop(key)
        last = await client.rpop(key)
        return {
            "rpush_length": tail_length, "lpush_length": head_length, "queued": queued,
            "length": length, "lpop": first, "rpop": last,
            "remaining": await client.lrange(key, 0, -1), "remaining_length": await client.llen(key),
        }


async def set_demo():
    async with isolated_keys("handled_devices") as (client, (key,)):
        added = await client.sadd(key, "T001", "T002")
        duplicate = await client.sadd(key, "T001")
        members = sorted(await client.smembers(key))
        count = await client.scard(key)
        contains = await client.sismember(key, "T001")
        removed = await client.srem(key, "T001")
        return {
            "added": added, "duplicate_added": duplicate, "members": members, "count": count,
            "contains_before": contains, "removed": removed,
            "contains_after": await client.sismember(key, "T001"),
            "remaining": sorted(await client.smembers(key)), "remaining_count": await client.scard(key),
        }


async def sorted_set_demo():
    async with isolated_keys("diagnosis_priority") as (client, (key,)):
        added = await client.zadd(key, {"T001": 10, "T002": 30, "T003": 20})
        ascending = await client.zrange(key, 0, -1, withscores=True)
        descending = await client.zrange(key, 0, -1, desc=True, withscores=True)
        score = await client.zscore(key, "T002")
        rank = await client.zrank(key, "T002")
        removed = await client.zrem(key, "T002")
        return {
            "added": added, "ascending": ascending, "descending": descending,
            "top_score": score, "ascending_rank": rank, "removed": removed,
            "remaining": await client.zrange(key, 0, -1, desc=True),
        }


async def main():
    for name, experiment in (
        ("String", string_demo),
        ("Hash", hash_demo),
        ("List", list_demo),
        ("Set", set_demo),
        ("Sorted Set", sorted_set_demo),
    ):
        print(name, await experiment())


if __name__ == "__main__":
    asyncio.run(main())
