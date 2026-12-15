"""用独立 PostgreSQL 表和 Redis 键演示固件版本 Cache-Aside。"""

import asyncio
import sys
from importlib import import_module
from pathlib import Path
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy import CheckConstraint, Column, MetaData, Table, Text, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.sql import Select

if __package__:
    from .connection_demo import REDIS_URL
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from connection_demo import REDIS_URL

pg = import_module("03_sqlalchemy.connection_demo")
orm = import_module("03_sqlalchemy.orm_model_demo")

DEVICE_ID = "T001"
CACHE_TTL = 60


class FirmwareCacheService:
    def __init__(
        self, factory: async_sessionmaker[AsyncSession], redis: Redis, table: Table, key_prefix: str,
    ) -> None:
        self.factory = factory
        self.redis = redis
        self.table = table
        self.key_prefix = key_prefix

    def key(self, device_id: str) -> str:
        return f"{self.key_prefix}{device_id}"

    async def get_firmware(self, device_id: str) -> str | None:
        key = self.key(device_id)
        cached = await self.redis.get(key)
        if cached is not None:
            return cached

        async with self.factory() as session:
            version = await session.scalar(
                select(self.table.c.firmware_version).where(self.table.c.device_id == device_id)
            )
        if version is not None:
            await self.redis.set(key, version, ex=CACHE_TTL)
        return version

    async def update_firmware(self, device_id: str, version: str) -> None:
        async with self.factory.begin() as session:
            changed = await session.scalar(
                update(self.table)
                .where(self.table.c.device_id == device_id)
                .values(firmware_version=version)
                .returning(self.table.c.device_id)
            )
            if changed is None:
                raise LookupError(device_id)
        # 退出事务上下文并成功提交后才访问 Redis。
        await self.redis.delete(self.key(device_id))


async def wait_for_expiry(redis: Redis, key: str, seconds: int = 1) -> int:
    """缩短已存在的实验键 TTL，用有上限的 EXISTS 轮询观测过期。"""
    if not await redis.expire(key, seconds):
        raise RuntimeError("待验证 TTL 的键不存在")
    ttl = await redis.ttl(key)
    async with asyncio.timeout(seconds + 2):
        while await redis.exists(key):
            await asyncio.sleep(0.025)
    return ttl


async def run_async(url, schema, table, experiment):
    # 复用现有数据库 URL 和异步实验的 READ COMMITTED、连接超时及 Session 设置。
    engine = create_async_engine(
        url, isolation_level="READ COMMITTED",
        connect_args={"connect_timeout": 5, "application_name": schema},
    )
    pool = engine.pool
    reads = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        if context.compiled is not None and isinstance(context.compiled.statement, Select):
            reads.append(statement)

    event.listen(engine.sync_engine, "after_cursor_execute", record_query)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        redis = Redis.from_url(
            REDIS_URL, decode_responses=True, socket_connect_timeout=5, socket_timeout=5,
        )
        service = FirmwareCacheService(factory, redis, table, f"agent_lab:firmware:{schema}:")
        key = service.key(DEVICE_ID)
        try:
            result = await experiment(service, reads)
        finally:
            try:
                await redis.delete(key)
                if await redis.exists(key):
                    raise AssertionError("固件实验缓存键仍存在")
            finally:
                await redis.aclose()
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", record_query)
        borrowed = pool.checkedout()
        await engine.dispose()
        connections = (borrowed, pool.checkedout(), pool.checkedin())
        if connections != (0, 0, 0):
            raise AssertionError(f"异步连接池未释放：{connections}")
    return result, connections


def run_experiment(password, experiment):
    """同步创建与清理专用 Schema，仅在独立事件循环内使用异步资源。"""
    schema = f"firmware_cache_{uuid4().hex}"
    table = Table(
        "device_firmware", MetaData(), Column("device_id", Text, primary_key=True),
        Column("firmware_version", Text, nullable=False),
        CheckConstraint("firmware_version <> ''", name="ck_firmware_version_nonempty"),
        schema=schema,
    )
    engine = pg.create_lab_engine(password, application_name=schema)
    try:
        with engine.begin() as conn:
            conn.execute(CreateSchema(schema))
            table.create(conn)
            conn.execute(table.insert().values(device_id=DEVICE_ID, firmware_version="1.0.0"))
        try:
            loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
            result, connections = asyncio.run(
                run_async(engine.url, schema, table, experiment), loop_factory=loop_factory,
            )
        finally:
            with engine.begin() as conn:
                table.drop(conn)
                conn.execute(DropSchema(schema))
            orm.verify_schema_removed(password, schema)
    finally:
        engine.dispose()
    return result, connections, schema


async def demonstrate(service, reads):
    key = service.key(DEVICE_ID)
    assert await service.redis.get(key) is None
    first = await service.get_firmware(DEVICE_ID)
    ttl = await service.redis.ttl(key)
    print("首次查询（未命中）", first, "累计数据库查询", len(reads), "TTL", ttl)
    assert first == "1.0.0" and len(reads) == 1 and 0 < ttl <= CACHE_TTL
    second = await service.get_firmware(DEVICE_ID)
    print("再次查询（命中）", second, "累计数据库查询", len(reads))
    assert second == first and len(reads) == 1
    short_ttl = await wait_for_expiry(service.redis, key)
    reloaded = await service.get_firmware(DEVICE_ID)
    print("缩短 TTL 并过期后", short_ttl, "秒", reloaded, "累计数据库查询", len(reads))
    assert reloaded == first and len(reads) == 2
    await service.update_firmware(DEVICE_ID, "2.0.0")
    absent = await service.redis.exists(key) == 0
    print("提交后缓存键已删除", absent)
    assert absent
    latest = await service.get_firmware(DEVICE_ID)
    print("失效后重新查询", latest, "累计数据库查询", len(reads))
    assert latest == "2.0.0" and len(reads) == 3


if __name__ == "__main__":
    _, resources, lab_schema = run_experiment(pg.read_password(), demonstrate)
    print("实验键及 Schema 已清理", lab_schema, "连接池", resources)
