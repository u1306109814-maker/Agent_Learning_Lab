"""离线配置与授权检查，以及显式启用的 PostgreSQL 真实集成测试。"""

import os
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("05_langgraph_store.postgres_store_demo")


@pytest.fixture
def schema(demo):
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用真实 PostgreSQL 测试")
    if not os.getenv("PGPASSWORD"):
        pytest.fail("已启用集成测试，缺少 PGPASSWORD", pytrace=False)
    value = demo.initialize_schema()
    try:
        yield value
    finally:
        demo.remove_schema(value)


def test_invalid_schema_rejected_before_connection(demo, monkeypatch):
    connect = Mock()
    monkeypatch.setattr(demo.psycopg, "connect", connect)
    for schema in ("public", "store_lab_bad", "store_lab_" + "x" * 32):
        with pytest.raises(ValueError):
            with demo.open_store(schema):
                pytest.fail("无效 Schema 不应创建 Store")
    connect.assert_not_called()


def test_unauthorized_device_rejected_before_store_read(demo):
    store = Mock()
    with pytest.raises(PermissionError):
        demo.read_device_memory(store, "user001", "SIM-001", {"SIM-002"})
    store.get.assert_not_called()


def test_postgres_setup_and_basic_read_write(demo, schema):
    with demo.open_store(schema) as store:
        tables = store.conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname=current_schema()"
        ).fetchall()
        assert {row["tablename"] for row in tables} == {"store", "store_migrations"}
        namespace = demo.preference_namespace("user001")
        store.put(namespace, "report_language", {"language": "中文"})
        item = store.get(namespace, "report_language")
        assert item.namespace == namespace and item.value == {"language": "中文"}
        assert store.get(namespace, "missing") is None
        assert [item.key for item in store.search(namespace)] == ["report_language"]


def test_fixed_key_update_and_delete(demo, schema):
    with demo.open_store(schema) as store:
        namespace = demo.preference_namespace("user001")
        store.put(namespace, "report_language", {"language": "中文"})
        store.put(namespace, "report_language", {"language": "英文"})
        store.put(namespace, "other", {"keep": True})
        assert store.get(namespace, "report_language").value == {"language": "英文"}
        assert sorted(item.key for item in store.search(namespace)) == ["other", "report_language"]
        store.delete(namespace, "report_language")
        assert store.get(namespace, "report_language") is None
        assert store.get(namespace, "other").value == {"keep": True}


def test_namespace_user_and_device_isolation(demo, schema):
    with demo.open_store(schema) as store:
        user = demo.preference_namespace("user001")
        device = demo.device_namespace("user001", "SIM-001")
        other_device = demo.device_namespace("user001", "SIM-002")
        store.put(user, "report_language", {"language": "中文"})
        store.put(device, "temperature_anomaly", {"event": "温度异常"})
        store.put(other_device, "temperature_anomaly", {"event": "正常"})
        assert {item.namespace for item in store.search(("users", "user001"))} == {
            user, device, other_device,
        }
        assert store.search(("users", "user002")) == []
        assert store.get(demo.preference_namespace("user002"), "report_language") is None
        assert demo.read_device_memory(store, "user002", "SIM-001", {"SIM-001"}) is None
        assert store.get(user, "temperature_anomaly") is None
        assert demo.read_device_memory(store, "user001", "SIM-002", {"SIM-002"}).value == {"event": "正常"}
        with pytest.raises(PermissionError):
            demo.read_device_memory(store, "user001", "SIM-001", {"SIM-002"})
        assert store.get(device, "temperature_anomaly").value == {"event": "温度异常"}


def test_independent_store_instances_share_committed_data(demo, schema):
    namespace = demo.preference_namespace("user001")
    with demo.open_store(schema) as first, demo.open_store(schema) as second:
        assert first.conn.info.backend_pid != second.conn.info.backend_pid
        first.put(namespace, "report_language", {"language": "中文"})
        assert second.get(namespace, "report_language").value == {"language": "中文"}
        second.put(namespace, "report_language", {"language": "英文"})
        assert first.get(namespace, "report_language").value == {"language": "英文"}
    assert first.conn.closed and second.conn.closed


def test_memory_survives_close_and_reopen(demo, schema):
    namespace = demo.preference_namespace("user001")
    with demo.open_store(schema) as original:
        original.put(namespace, "report_language", {"language": "中文"})
        backend = original.conn.info.backend_pid
    assert original.conn.closed
    with demo.open_store(schema) as reopened:
        assert reopened is not original and reopened.conn.info.backend_pid != backend
        assert reopened.get(namespace, "report_language").value == {"language": "中文"}


def test_exception_does_not_leak_connection(demo, schema):
    with pytest.raises(RuntimeError, match="injected failure"):
        with demo.open_store(schema) as store:
            namespace = demo.preference_namespace("user001")
            store.put(namespace, "report_language", {"language": "中文"})
            raise RuntimeError("injected failure")
    assert store.conn.closed
    with demo.open_store(schema) as reopened:
        assert reopened.get(namespace, "report_language").value == {"language": "中文"}
