"""真实 Redis 与 PostgreSQL 集成测试，每项使用独立 Schema。"""

import os
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def lab(monkeypatch):
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用 Redis 与 PostgreSQL 集成测试")
    password = os.getenv("PGPASSWORD")
    if not password:
        pytest.fail("已启用集成测试，缺少 PGPASSWORD", pytrace=False)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("03_redis.cache_demo")

    def run(experiment):
        _, connections, _ = demo.run_experiment(password, experiment)
        assert connections == (0, 0, 0)

    return demo, run


async def read_database(service, device):
    async with service.factory() as session:
        return await session.scalar(
            select(service.table.c.firmware_version).where(service.table.c.device_id == device)
        )


def test_cache_miss_queries_database_and_sets_sixty_second_ttl(lab):
    demo, run = lab

    async def experiment(service, reads):
        key = service.key(demo.DEVICE_ID)
        assert await service.redis.get(key) is None
        assert await service.get_firmware(demo.DEVICE_ID) == "1.0.0"
        assert len(reads) == 1
        assert await service.redis.get(key) == "1.0.0"
        assert 0 < await service.redis.ttl(key) <= 60

    run(experiment)


def test_cache_hit_does_not_query_database_again(lab):
    demo, run = lab

    async def experiment(service, reads):
        assert await service.get_firmware(demo.DEVICE_ID) == "1.0.0"
        assert await service.get_firmware(demo.DEVICE_ID) == "1.0.0"
        assert len(reads) == 1

    run(experiment)


def test_expired_cache_reloads_from_database(lab):
    demo, run = lab

    async def experiment(service, reads):
        device = demo.DEVICE_ID
        key = service.key(device)
        assert await service.get_firmware(device) == "1.0.0"
        assert 0 <= await demo.wait_for_expiry(service.redis, key) <= 1
        assert await service.redis.ttl(key) == -2
        assert await service.get_firmware(device) == "1.0.0"
        assert len(reads) == 2
        assert 0 < await service.redis.ttl(key) <= 60

    run(experiment)


def test_database_commit_is_visible_when_redis_delete_starts(lab):
    demo, run = lab

    async def experiment(service, reads):
        device = demo.DEVICE_ID
        key = service.key(device)
        assert await service.get_firmware(device) == "1.0.0"
        delete = service.redis.delete

        async def observe_then_delete(*keys):
            # 从独立 Session 读取，真实提交完成后才看得到 2.0.0。
            assert await read_database(service, device) == "2.0.0"
            assert await service.redis.get(key) == "1.0.0"
            return await delete(*keys)

        with patch.object(service.redis, "delete", new_callable=AsyncMock,
                          side_effect=observe_then_delete) as observed:
            await service.update_firmware(device, "2.0.0")
            observed.assert_awaited_once_with(key)
        assert await service.redis.get(key) is None

    run(experiment)


def test_invalidated_cache_reloads_latest_version(lab):
    demo, run = lab

    async def experiment(service, reads):
        device = demo.DEVICE_ID
        assert await service.get_firmware(device) == "1.0.0"
        await service.update_firmware(device, "2.0.0")
        assert await service.get_firmware(device) == "2.0.0"
        assert await service.redis.get(service.key(device)) == "2.0.0"
        assert len(reads) == 2

    run(experiment)


def test_database_update_failure_does_not_delete_cache(lab):
    demo, run = lab

    async def experiment(service, reads):
        device = demo.DEVICE_ID
        assert await service.get_firmware(device) == "1.0.0"
        with patch.object(service.redis, "delete", wraps=service.redis.delete) as observed:
            with pytest.raises(IntegrityError) as caught:
                await service.update_firmware(device, "")
            observed.assert_not_called()
        assert caught.value.orig.sqlstate == "23514"
        assert caught.value.orig.diag.constraint_name == "ck_firmware_version_nonempty"
        assert await read_database(service, device) == "1.0.0"
        assert await service.redis.get(service.key(device)) == "1.0.0"

    run(experiment)
