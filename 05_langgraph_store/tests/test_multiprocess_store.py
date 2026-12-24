import os
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def lab(monkeypatch):
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("真实 PostgreSQL 测试未启用")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("05_langgraph_store.multiprocess_demo")
    schema = demo.initialize_schema()
    try:
        yield demo, schema
    finally:
        demo.remove_schema(schema)


def test_two_processes_share_and_write_distinct_keys(lab):
    demo, schema = lab
    reports, codes = demo.run_processes(schema)
    assert codes == [0, 0]
    assert len({row[0] for row in reports}) == len({row[1] for row in reports}) == 2
    assert all(row[2] for row in reports)
    demo.wait_connections_closed(schema)
    with demo.open_store(schema) as store:
        device = demo.device_namespace("user001", "SIM-001")
        assert {item.key for item in store.search(device)} == {"temperature_anomaly", "worker-0", "worker-1"}
        assert store.search(("users", "user002")) == []
        assert store.search(demo.device_namespace("user001", "SIM-002")) == []
    demo.wait_connections_closed(schema)


def test_committed_data_survives_abrupt_worker_exit(lab):
    demo, schema = lab
    _, codes = demo.run_processes(schema, crash=True)
    assert codes == [7]
    demo.wait_connections_closed(schema)
    with demo.open_store(schema) as store:
        assert store.get(demo.preference_namespace("user001"), "crash_committed").value == {"value": 1}
    demo.wait_connections_closed(schema)
