"""数据库配置、连接池和独立实验 Schema 初始化。"""

import argparse
import asyncio
import os
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import URL, inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from .models import Base, DiagnosisTask


@dataclass(frozen=True)
class DatabaseSettings:
    url: URL
    schema: str

    def __post_init__(self):
        if not re.fullmatch(r"fastapi_lab_[0-9a-f]{32}", self.schema):
            raise ValueError("需要本实验专用的 UUID Schema")

    @classmethod
    def from_env(cls, schema=None):
        password = os.getenv("PGPASSWORD")
        if not password:
            raise RuntimeError("缺少 PGPASSWORD")
        url = URL.create("postgresql+psycopg", username="agent_user", password=password,
                         host="127.0.0.1", port=5432, database="agent_lab")
        return cls(url, schema or os.getenv("FASTAPI_LAB_SCHEMA", ""))


def selector_loop():
    return asyncio.SelectorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()


def make_engine(settings):
    return create_async_engine(
        settings.url, pool_size=2, max_overflow=0, pool_timeout=5,
        connect_args={"connect_timeout": 5, "application_name": f"{settings.schema}_{os.getpid()}"},
        execution_options={"schema_translate_map": {None: settings.schema}},
    )


async def prepare(engine):
    async with engine.connect() as conn:
        await conn.execute(select(DiagnosisTask.id).limit(0))


@asynccontextmanager
async def database_lifespan(app):
    settings = app.state.database_settings or DatabaseSettings.from_env()
    engine = make_engine(settings)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        await prepare(engine)
        app.state.engine = engine
        app.state.session_factory = factory
        yield
    finally:
        try:
            await engine.dispose()
        finally:
            app.state.engine = None
            app.state.session_factory = None


async def initialize(settings):
    engine = make_engine(settings)
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(settings.schema))
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(DiagnosisTask.__table__.insert(), [
                {"device_id": "STM32-DEMO", "question": f"{status} 状态示例", "timeout": 30,
                 "enable_mcp": False, "status": status}
                for status in ("running", "completed", "failed")
            ])
    finally:
        await engine.dispose()


async def remove(settings):
    engine = make_engine(settings)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.execute(DropSchema(settings.schema))
    finally:
        await engine.dispose()
    verifier = make_engine(settings)
    try:
        async with verifier.connect() as conn:
            exists = await conn.run_sync(lambda sync: inspect(sync).has_schema(settings.schema))
            if exists:
                raise RuntimeError("实验 Schema 清理验证失败")
    finally:
        await verifier.dispose()


def main():
    parser = argparse.ArgumentParser(description="初始化或清理 FastAPI 独立实验 Schema")
    parser.add_argument("action", choices=("init", "drop"))
    parser.add_argument("--schema")
    args = parser.parse_args()
    if args.action == "drop" and not args.schema:
        parser.error("drop 必须明确指定 --schema")
    settings = DatabaseSettings.from_env(args.schema or f"fastapi_lab_{uuid4().hex}")
    action = initialize if args.action == "init" else remove
    asyncio.run(action(settings), loop_factory=selector_loop)
    print(settings.schema)


if __name__ == "__main__":
    main()
