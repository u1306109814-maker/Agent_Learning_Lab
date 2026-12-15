"""用独立短期测试键验证本机 Redis 的异步连接。"""

import asyncio
from uuid import uuid4

from redis.asyncio import Redis

REDIS_URL = "redis://127.0.0.1:6379/0"


async def verify_connection() -> dict[str, bool | int | str]:
    key = f"agent_lab:connection_test:{uuid4().hex}"
    value = "agent-lab"
    client = Redis.from_url(
        REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5,
    )
    created = False
    try:
        pong = await client.ping()
        if pong is not True:
            raise RuntimeError("Redis PING 未返回 True")

        # 写入时先设置兜底过期时间，随后单独演示 EXPIRE。
        created = await client.set(key, value, ex=60, nx=True) is True
        if not created:
            raise RuntimeError("Redis SET 未创建测试键")
        read_back = await client.get(key)
        if read_back != value:
            raise RuntimeError("Redis GET 返回的值不一致")
        expired = await client.expire(key, 30)
        ttl = await client.ttl(key)
        if expired is not True or not 0 < ttl <= 30:
            raise RuntimeError(f"Redis EXPIRE 或 TTL 验证失败，TTL={ttl}")

        deleted = await client.delete(key)
        if deleted != 1:
            raise RuntimeError(f"Redis DEL 预期删除 1 个键，实际删除 {deleted} 个")
        created = False
        if await client.get(key) is not None:
            raise RuntimeError("Redis DEL 后测试键仍存在")

        return {"PING": pong, "SET": True, "GET": read_back, "EXPIRE": expired, "TTL": ttl, "DEL": deleted}
    finally:
        try:
            if created:
                await client.delete(key)
        finally:
            await client.aclose()


def main() -> None:
    results = asyncio.run(verify_connection())
    for command, result in results.items():
        print(f"{command} = {result}")
    print("测试键已删除，异步客户端已关闭")


if __name__ == "__main__":
    main()
