"""验证 SQLAlchemy 真实连接以及正常和异常路径的资源释放。"""

from importlib import import_module
from pathlib import Path

import pytest
from psycopg.errors import DivisionByZero
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError


@pytest.fixture
def observed_engine(monkeypatch, postgres_password):
    """给演示创建的真实 Engine 注册资源事件，保留其生产调用路径。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("03_sqlalchemy.connection_demo")
    create_engine = demo.create_engine
    events = []
    engines = []

    def observe(*args, **kwargs):
        """记录连接归还、Psycopg 物理连接关闭和 Engine 释放。"""
        engine = create_engine(*args, **kwargs)
        engines.append(engine)

        def on_checkin(dbapi_connection, connection_record):
            """记录连接已经回到池中。"""
            events.append("checkin")

        def on_close(dbapi_connection, connection_record):
            """保留正在关闭的物理连接，供事后核对 closed 标志。"""
            events.append(("close", dbapi_connection))

        def on_dispose(disposed_engine):
            """记录 Engine 已释放原连接池。"""
            events.append("dispose")

        event.listen(engine, "checkin", on_checkin)
        event.listen(engine, "close", on_close)
        event.listen(engine, "engine_disposed", on_dispose)
        return engine

    monkeypatch.setattr(demo, "create_engine", observe)
    return demo, engines, events


def assert_released(engines, events):
    """核对真实连接先归还、再物理关闭，随后 Engine 释放。"""
    assert len(engines) == 1
    assert engines[0].dialect.driver == "psycopg"
    checkin, (close, dbapi_connection), dispose = events
    assert (checkin, close, dispose) == ("checkin", "close", "dispose")
    assert dbapi_connection.closed


def test_real_connection(postgres_password, observed_engine):
    """确认通过 Psycopg 登录实验库、查询回执正确且资源已释放。"""
    demo, engines, events = observed_engine
    probe, database, user, version = demo.query_database(postgres_password)
    assert (probe, database, user) == (1, "agent_lab", "agent_user")
    assert version.startswith("PostgreSQL 17.")
    assert_released(engines, events)


def test_query_failure_releases_resources(postgres_password, observed_engine, monkeypatch):
    """成功连接后触发真实 SQL 错误，核对异常传播与资源释放。"""
    demo, engines, events = observed_engine
    text = demo.text

    def failing_probe(query):
        """只替换探测查询，通过真实服务器触发除零错误。"""
        return text("SELECT 1 / 0" if query == "SELECT 1" else query)

    monkeypatch.setattr(demo, "text", failing_probe)
    with pytest.raises(DBAPIError) as error:
        demo.query_database(postgres_password)
    assert isinstance(error.value.orig, DivisionByZero)
    assert error.value.orig.sqlstate == "22012"
    assert_released(engines, events)
