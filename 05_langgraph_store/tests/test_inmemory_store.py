from importlib import import_module
from pathlib import Path

import pytest
from langgraph.store.memory import InMemoryStore


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("05_langgraph_store.store_demo")


def test_put_and_get(demo):
    store = InMemoryStore()
    namespace = demo.preference_namespace("user001")
    store.put(namespace, "report_language", {"language": "中文"})
    item = store.get(namespace, "report_language")
    assert item is not None and item.namespace == namespace
    assert item.key == "report_language" and item.value == {"language": "中文"}
    assert store.get(namespace, "missing") is None


def test_search_namespace_prefix(demo):
    store = InMemoryStore()
    user = demo.preference_namespace("user001")
    device = demo.device_namespace("user001", "SIM-001")
    store.put(user, "report_language", {"language": "中文"})
    store.put(device, "temperature_anomaly", {"event": "曾出现温度异常"})
    assert {item.key for item in store.search(user)} == {"report_language"}
    assert {item.key for item in store.search(("users", "user001"))} == {
        "report_language", "temperature_anomaly",
    }


def test_delete_only_removes_requested_namespace_key(demo):
    store = InMemoryStore()
    user = demo.preference_namespace("user001")
    device = demo.device_namespace("user001", "SIM-001")
    store.put(user, "note", {"language": "中文"})
    store.put(device, "note", {"event": "温度异常"})
    assert store.get(user, "note").value == {"language": "中文"}
    assert store.get(device, "note").value == {"event": "温度异常"}
    store.delete(user, "note")
    assert store.get(user, "note") is None and store.search(user) == []
    assert store.get(device, "note").value == {"event": "温度异常"}


def test_user_namespace_isolation(demo):
    store = InMemoryStore()
    store.put(demo.preference_namespace("user001"), "report_language", {"language": "中文"})
    store.put(demo.device_namespace("user001", "SIM-001"), "temperature_anomaly", {"event": "温度异常"})
    assert store.get(demo.preference_namespace("user002"), "report_language") is None
    assert store.get(demo.device_namespace("user002", "SIM-001"), "temperature_anomaly") is None
    assert store.search(("users", "user002")) == []
    store.put(demo.preference_namespace("user002"), "report_language", {"language": "英文"})
    assert store.get(demo.preference_namespace("user001"), "report_language").value == {"language": "中文"}
    assert store.get(demo.preference_namespace("user002"), "report_language").value == {"language": "英文"}


def test_graph_calls_with_distinct_thread_ids_share_store(demo):
    store = InMemoryStore()
    graph = demo.build_graph(store)
    first = demo.call_graph(graph, "user001", "thread-A", write=True)
    second = demo.call_graph(graph, "user001", "thread-B")
    assert first["thread_id"] == "thread-A" and second["thread_id"] == "thread-B"
    assert first["language"] == second["language"] == "中文"
    assert demo.call_graph(graph, "user002", "thread-C")["language"] is None


def test_new_store_instance_does_not_share_memory(demo):
    original = InMemoryStore()
    namespace = demo.preference_namespace("user001")
    demo.call_graph(demo.build_graph(original), "user001", "thread-A", write=True)
    replacement = InMemoryStore()
    assert replacement.get(namespace, "report_language") is None
    assert replacement.search(namespace) == []
    assert demo.call_graph(demo.build_graph(replacement), "user001", "thread-A")["language"] is None
    assert original.get(namespace, "report_language").value == {"language": "中文"}
