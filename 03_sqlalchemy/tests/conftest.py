"""SQLAlchemy 实验共用的真实 PostgreSQL 测试开关与密码。"""

import os

import pytest


@pytest.fixture
def postgres_password() -> str:
    """沿用已有集成开关，显式启用后只从环境变量读取密码。"""
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用 SQLAlchemy 集成测试")
    password = os.getenv("PGPASSWORD")
    if not password:
        pytest.fail("已启用 SQLAlchemy 集成测试，缺少 PGPASSWORD", pytrace=False)
    return password
