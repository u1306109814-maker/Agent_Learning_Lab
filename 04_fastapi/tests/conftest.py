import asyncio
import os
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture(autouse=True)
def app_path(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def pg_lab():
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用真实 PostgreSQL 实验")
    from diagnosis_api.database import DatabaseSettings, initialize, remove, selector_loop

    settings = DatabaseSettings.from_env(f"fastapi_lab_{uuid4().hex}")
    asyncio.run(initialize(settings), loop_factory=selector_loop)
    try:
        yield settings
    finally:
        asyncio.run(remove(settings), loop_factory=selector_loop)
