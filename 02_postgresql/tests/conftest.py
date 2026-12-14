"""为 PostgreSQL 集成测试提供显式开关、密码和独立实验表名。"""

import os
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.fixture(scope="session")
def postgres_password() -> str:
    """未开启时跳过，开启后只从 PGPASSWORD 取密码。"""
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用 PostgreSQL 集成测试")
    password = os.getenv("PGPASSWORD")
    if not password:
        pytest.fail("已启用 PostgreSQL 集成测试，缺少 PGPASSWORD", pytrace=False)
    return password


@pytest.fixture
def demo_path(monkeypatch):
    """为离线单元测试和数据库集成测试提供实验模块路径。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def demos(demo_path, postgres_password):
    """通过集成测试开关后导入连接和 CRUD 演示。"""
    import connection_demo
    import crud_demo

    return connection_demo, crud_demo


@pytest.fixture
def experiment_name(monkeypatch, demos, postgres_password):
    """提供 UUID 并只读核对清理结果，删除由成功建表的演示负责。"""
    connection_demo, crud_demo = demos
    table_id = uuid4()
    name = f"crud_demo_{table_id.hex}"
    monkeypatch.setattr(crud_demo, "uuid4", lambda: table_id)
    yield name

    with connection_demo.connect_lab(postgres_password) as conn:
        table_exists = conn.execute(
            "SELECT to_regclass(%s) IS NOT NULL", (f"public.{name}",)
        ).fetchone()[0]
    assert not table_exists, f"public.{name} 仍存在，请核对本轮建表和清理结果"
