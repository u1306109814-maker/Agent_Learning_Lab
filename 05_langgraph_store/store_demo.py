"""STM32 诊断记忆实验，使用 LangGraph 原生 InMemoryStore。"""

from typing import NotRequired, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, END, StateGraph
from langgraph.runtime import Runtime
from langgraph.store.memory import InMemoryStore


def preference_namespace(user_id: str) -> tuple[str, ...]:
    return ("users", user_id, "preferences")


def device_namespace(user_id: str, device_id: str) -> tuple[str, ...]:
    return ("users", user_id, "devices", device_id)


class UserContext(TypedDict):
    user_id: str


class MemoryState(TypedDict):
    write: bool
    language: NotRequired[str | None]
    thread_id: NotRequired[str]


def memory_node(state: MemoryState, config: RunnableConfig, runtime: Runtime[UserContext]):
    """从调用上下文确定用户范围，同一用户的 namespace 不包含 thread_id。"""
    store = runtime.store
    if store is None:
        raise RuntimeError("未配置 Store")
    namespace = preference_namespace(runtime.context["user_id"])
    if state["write"]:
        store.put(namespace, "report_language", {"language": "中文"})
    item = store.get(namespace, "report_language")
    return {
        "language": item.value["language"] if item else None,
        "thread_id": config["configurable"]["thread_id"],
    }


def build_graph(store: InMemoryStore):
    graph = StateGraph(MemoryState, context_schema=UserContext)
    graph.add_node("memory", memory_node)
    graph.add_edge(START, "memory")
    graph.add_edge("memory", END)
    return graph.compile(store=store)


def call_graph(graph, user_id: str, thread_id: str, *, write: bool = False):
    return graph.invoke(
        {"write": write},
        config={"configurable": {"thread_id": thread_id}},
        context={"user_id": user_id},
    )


def main():
    store = InMemoryStore()
    user = preference_namespace("user001")
    device = device_namespace("user001", "SIM-001")

    store.put(user, "report_language", {"language": "中文"})
    store.put(device, "temperature_anomaly", {"device_id": "SIM-001", "event": "曾出现温度异常"})
    print("用户记忆", store.get(user, "report_language").value)
    print("设备记忆", store.get(device, "temperature_anomaly").value)
    print("用户自己的记忆", [(item.namespace, item.key, item.value) for item in store.search(("users", "user001"))])
    print("其他 Namespace 读取设备记忆", store.get(user, "temperature_anomaly"))
    print("另一用户的记忆", store.search(("users", "user002")))

    store.delete(user, "report_language")
    print("删除语言记忆后", store.get(user, "report_language"))
    graph = build_graph(store)
    print("线程 A 写入", call_graph(graph, "user001", "thread-A", write=True))
    print("线程 B 读取", call_graph(graph, "user001", "thread-B"))
    print("另一用户读取", call_graph(graph, "user002", "thread-C"))
    new_store = InMemoryStore()
    print("新 Store", call_graph(build_graph(new_store), "user001", "thread-A"))


if __name__ == "__main__":
    main()
