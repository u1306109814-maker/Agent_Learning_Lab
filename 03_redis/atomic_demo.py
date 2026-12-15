"""用真实 Redis 验证并发计数和按用户隔离的 Lua 固定窗口限流。"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from redis.asyncio import Redis

if __package__:
    from .connection_demo import REDIS_URL
else:
    from connection_demo import REDIS_URL

KEY_PREFIX = "agent_lab:atomic:"
WINDOW_SECONDS = 60
REQUEST_LIMIT = 20

# 两个 EVAL 脚本共享固定的计数逻辑。运行时的键、窗口和限额只通过参数传入。
INCREMENT_WINDOW = """
local window = tonumber(ARGV[1])
if not window or window < 1 or window > 2147483647 or window % 1 ~= 0 then
    return redis.error_reply('ERR invalid window seconds')
end
local new_key = redis.call('EXISTS', KEYS[1]) == 0
local count = redis.call('INCR', KEYS[1])
if new_key then
    redis.call('EXPIRE', KEYS[1], window)
end
local ttl = redis.call('TTL', KEYS[1])
"""
COUNTER_SCRIPT = INCREMENT_WINDOW + "return {count, ttl}"
LIMIT_SCRIPT = """
local limit = tonumber(ARGV[2])
if not limit or limit < 1 or limit > 2147483647 or limit % 1 ~= 0 then
    return redis.error_reply('ERR invalid request limit')
end
""" + INCREMENT_WINDOW + """
local allowed = 0
if count <= limit then
    allowed = 1
end
return {count, allowed, ttl}
"""


@dataclass(frozen=True)
class LimitDecision:
    count: int
    allowed: bool
    ttl: int


@asynccontextmanager
async def isolated_keys(*names: str):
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


async def concurrent_incr(client: Redis, key: str) -> tuple[list[int], int]:
    await client.set(key, 0)
    # 等待所有请求结束，即使其中一个出错，也先等其他请求退出后再清理键。
    results = await asyncio.gather(*(client.incr(key) for _ in range(100)), return_exceptions=True)
    increments = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        increments.append(result)
    return increments, int(await client.get(key))


async def increment_with_ttl(client: Redis, key: str, seconds: int = WINDOW_SECONDS) -> tuple[int, int]:
    if type(seconds) is not int or seconds < 1:
        raise ValueError("窗口时长必须是正整数秒")
    count, ttl = await client.eval(COUNTER_SCRIPT, 1, key, seconds)
    return count, ttl


async def check_limit(
    client: Redis, key: str, seconds: int = WINDOW_SECONDS, limit: int = REQUEST_LIMIT,
) -> LimitDecision:
    if type(seconds) is not int or seconds < 1 or type(limit) is not int or limit < 1:
        raise ValueError("窗口时长和限额必须是正整数")
    count, allowed, ttl = await client.eval(LIMIT_SCRIPT, 1, key, seconds, limit)
    return LimitDecision(count, allowed == 1, ttl)


async def concurrent_limit(client: Redis, key: str, requests: int) -> list[LimitDecision]:
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(check_limit(client, key)) for _ in range(requests)]
    return [task.result() for task in tasks]


async def wait_for_expiry(client: Redis, key: str) -> int:
    """本实验只用 1 秒窗口验证实际过期，轮询设有总时限。"""
    async with asyncio.timeout(3):
        while await client.exists(key):
            await asyncio.sleep(0.025)
    return await client.ttl(key)


async def main():
    async with isolated_keys(
        "incr", "lua_counter", "user:sequential", "user:concurrent", "user:other", "user:short",
    ) as (client, (counter, lua, sequential, concurrent, other, short)):
        increments, final = await concurrent_incr(client, counter)
        assert sorted(increments) == list(range(1, 101)) and final == 100
        print("并发 INCR", "请求数", len(increments), "最终值", final)

        first = await increment_with_ttl(client, lua)
        # 将现有窗口缩短，确定性地区分保留旧截止时间与重复设置 60 秒。
        shortened = await client.expire(lua, 5)
        deadline = await client.pexpiretime(lua)
        second = await increment_with_ttl(client, lua)
        same_deadline = await client.pexpiretime(lua) == deadline
        assert first[0] == 1 and second[0] == 2 and 0 < first[1] <= WINDOW_SECONDS
        assert 0 <= second[1] <= 5
        assert shortened and deadline > 0 and same_deadline
        print("Lua 计数", first, second, "过期时间点保持", same_deadline)

        sequential_results = [await check_limit(client, sequential) for _ in range(21)]
        assert all(item.allowed for item in sequential_results[:20]) and not sequential_results[-1].allowed
        print("顺序限流", "第 20 次", sequential_results[19], "第 21 次", sequential_results[20])
        decisions = await concurrent_limit(client, concurrent, 50)
        allowed = sum(item.allowed for item in decisions)
        assert sorted(item.count for item in decisions) == list(range(1, 51))
        assert all(item.allowed == (item.count <= REQUEST_LIMIT) for item in decisions)
        assert allowed == 20 and await client.get(concurrent) == "50"
        other_decision = await check_limit(client, other)
        assert other_decision.count == 1 and other_decision.allowed
        print("并发限流", "允许", allowed, "拒绝", len(decisions) - allowed,
              "最终计数", await client.get(concurrent), "独立用户", other_decision)

        before = await check_limit(client, short, seconds=1, limit=1)
        expired = await wait_for_expiry(client, short)
        after = await check_limit(client, short, seconds=1, limit=1)
        assert expired == -2 and before.count == after.count == 1 and after.allowed
        print("1 秒窗口过期", before, "过期 TTL", expired, "下一窗口", after)
    print("本轮测试键已删除，异步客户端已关闭")


if __name__ == "__main__":
    asyncio.run(main())
