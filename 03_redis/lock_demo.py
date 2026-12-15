"""单实例 Redis 上的诊断任务租约与 Token 校验演示。"""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import uuid4

from redis.asyncio import Redis

if __package__:
    from .connection_demo import REDIS_URL
else:
    from connection_demo import REDIS_URL

LOCK_PREFIX = "lock:diagnosis:"
DEMO_TASK_PREFIX = "agent_lab:"
RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class RedisLock:
    """一次租约使用一个实例，由持有协程顺序调用 acquire 和 release。"""

    def __init__(self, client: Redis, task_id: str, ttl_ms: int) -> None:
        if type(ttl_ms) is not int or ttl_ms <= 0:
            raise ValueError("TTL 必须是正整数毫秒")
        self.client = client
        self.key = f"{LOCK_PREFIX}{task_id}"
        self.ttl_ms = ttl_ms
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        return self._token

    async def acquire(self) -> bool:
        if self._token is not None:
            return False
        token = uuid4().hex
        if await self.client.set(self.key, token, nx=True, px=self.ttl_ms) is not True:
            return False
        self._token = token
        return True

    async def release(self) -> int:
        if self._token is None:
            return 0
        released = await self.client.eval(RELEASE_SCRIPT, 1, self.key, self._token)
        self._token = None
        return int(released)


@asynccontextmanager
async def contenders(*ttls_ms: int):
    """在同一 UUID 任务键上创建独立持有者，只用安全释放做清理。"""
    task_id = f"{DEMO_TASK_PREFIX}{uuid4().hex}:T001"
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(Redis.from_url(
            REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5,
        ))
        locks = tuple(RedisLock(client, task_id, ttl_ms) for ttl_ms in ttls_ms)
        for lock in locks:
            stack.push_async_callback(lock.release)
        yield client, locks


async def wait_for_expiry(client: Redis, key: str) -> int:
    """轮询 Redis PTTL，-2 表示锁键已不存在。"""
    async with asyncio.timeout(2):
        ttl = await client.pttl(key)
        while ttl != -2:
            await asyncio.sleep(0.02)
            ttl = await client.pttl(key)
    return ttl


async def basic_demo():
    async with contenders(5000, 5000) as (_, (first, second)):
        acquired = await first.acquire()
        blocked = await second.acquire()
        released = await first.release()
        retried = await second.acquire()
        return acquired, blocked, released, retried, await second.release()


async def contention_demo():
    async with contenders(*([5000] * 10)) as (_, locks):
        results = await asyncio.gather(*(lock.acquire() for lock in locks), return_exceptions=True)
        # 即使一个请求出错，也先等待所有争抢请求结束，避免清理后再写入。
        for result in results:
            if isinstance(result, BaseException):
                raise result
        winners = [lock for lock, acquired in zip(locks, results, strict=True) if acquired is True]
        losers = [lock for lock, acquired in zip(locks, results, strict=True) if acquired is False]
        if len(winners) != 1 or len(losers) != 9:
            raise AssertionError("预期只有一个协程获得锁")
        released = await winners[0].release()
        retried = await losers[0].acquire()
        return len(winners), len(losers), released, retried


async def expiry_demo():
    async with contenders(500, 5000) as (client, (old, new)):
        old_acquired = await old.acquire()
        old_token = old.token
        initial_ttl = await client.pttl(old.key)
        expired_ttl = await wait_for_expiry(client, old.key)
        acquired = await new.acquire()
        new_token = new.token
        old_release = await old.release()
        new_lock_kept = new_token is not None and await client.get(new.key) == new_token
        return {
            "old_acquired": old_acquired, "initial_ttl_ms": initial_ttl,
            "expired_pttl": expired_ttl, "new_acquired": acquired,
            "token_changed": old_token is not None and new_token is not None and old_token != new_token,
            "old_release": old_release, "new_lock_kept": new_lock_kept, "new_release": await new.release(),
        }


class InjectedFailure(RuntimeError):
    """模拟持锁期间的诊断异常。"""


async def fail_while_holding(lock: RedisLock) -> None:
    if not await lock.acquire():
        raise RuntimeError("异常实验未能获取锁")
    try:
        raise InjectedFailure("持锁工作失败")
    finally:
        await lock.release()


async def main():
    basic = await basic_demo()
    assert basic == (True, False, 1, True, 1)
    print("基本获取与释放", basic)
    contention = await contention_demo()
    assert contention == (1, 9, 1, True)
    print("并发争抢", "成功", contention[0], "失败", contention[1], "释放后重获", contention[3])
    recovery = await expiry_demo()
    assert recovery["old_acquired"] and 0 < recovery["initial_ttl_ms"] <= 500
    assert recovery["expired_pttl"] == -2 and recovery["new_acquired"] and recovery["token_changed"]
    assert recovery["old_release"] == 0 and recovery["new_lock_kept"] and recovery["new_release"] == 1
    print("过期恢复与 Token 校验", recovery)
    async with contenders(5000, 5000) as (client, (first, second)):
        try:
            await fail_while_holding(first)
        except InjectedFailure as exc:
            unlocked = await client.exists(first.key) == 0
            retried = await second.acquire()
            assert unlocked and retried
            print("异常路径", str(exc), "锁已释放", unlocked, "后续可获取", retried)
        else:
            raise AssertionError("持锁异常未传播")
    print("测试锁已清理，客户端已关闭")


if __name__ == "__main__":
    asyncio.run(main())
