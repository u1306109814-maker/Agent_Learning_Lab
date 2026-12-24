"""在专用 Schema 中验证原生同步 PostgresStore 的持久化。"""

import argparse
import os
import re
from contextlib import contextmanager
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from langgraph.store.postgres import PostgresStore

if __package__:
    from .store_demo import device_namespace, preference_namespace
else:
    from store_demo import device_namespace, preference_namespace

SCHEMA_PREFIX = "store_lab_"


def validate_schema(schema: str) -> str:
    if not re.fullmatch(r"store_lab_[0-9a-f]{32}", schema):
        raise ValueError("必须使用本实验的 UUID Schema")
    return schema


def connect_db(*, schema: str | None = None, autocommit: bool = False):
    if schema is not None:
        validate_schema(schema)
    password = os.environ.get("PGPASSWORD")
    if not password:
        raise RuntimeError("请设置本机 PostgreSQL 实验密码 PGPASSWORD")
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=os.getenv("PGPORT", "5432"),
        dbname=os.getenv("PGDATABASE", "agent_lab"),
        user=os.getenv("PGUSER", "agent_user"),
        password=password,
        autocommit=autocommit,
        row_factory=dict_row,
        prepare_threshold=0,
        connect_timeout=5,
        application_name=schema or "store_lab_admin",
        options=f"-c search_path={schema}" if schema is not None else "-c search_path=pg_catalog",
    )


@contextmanager
def open_store(schema: str):
    """日常读写使用独立连接，退出时关闭，初始化由独立入口完成。"""
    with connect_db(schema=validate_schema(schema), autocommit=True) as conn:
        if conn.execute("SELECT current_schema() AS name").fetchone()["name"] != schema:
            raise RuntimeError("实验 Schema 不存在，请先初始化")
        yield PostgresStore(conn)


def remove_schema(schema: str) -> None:
    """只处理指定实验 Schema 的官方非向量 Store 表，避免级联删除。"""
    identifier = sql.Identifier(validate_schema(schema))
    with connect_db() as conn:
        for table in ("store", "store_migrations"):
            conn.execute(sql.SQL("DROP TABLE IF EXISTS {}.{}").format(identifier, sql.Identifier(table)))
        conn.execute(sql.SQL("DROP SCHEMA {}").format(identifier))
    with connect_db() as observer:
        exists = observer.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname=%s) AS present", (schema,)
        ).fetchone()["present"]
        if exists:
            raise RuntimeError("独立检查发现实验 Schema 仍存在")


def initialize_schema() -> str:
    """单独建 Schema，再执行官方 setup 迁移。并发索引需要 autocommit。"""
    schema = f"{SCHEMA_PREFIX}{uuid4().hex}"
    with connect_db() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        with open_store(schema) as store:
            store.setup()
    except BaseException:
        remove_schema(schema)
        raise
    return schema


def read_device_memory(
    store: PostgresStore, user_id: str, device_id: str, allowed_devices: set[str] | frozenset[str],
):
    """模拟可信用户身份及设备准入，由应用层检查授权设备范围。"""
    if device_id not in allowed_devices:
        raise PermissionError("设备不在授权范围内")
    return store.get(device_namespace(user_id, device_id), "temperature_anomaly")


def demonstrate(schema: str) -> None:
    user = preference_namespace("user001")
    device = device_namespace("user001", "SIM-001")
    with open_store(schema) as first:
        first.put(user, "report_language", {"language": "中文"})
        first.put(device, "temperature_anomaly", {"device_id": "SIM-001", "event": "曾发生温度异常"})
        print("用户记忆", first.get(user, "report_language").value)
        print("设备记忆", read_device_memory(first, "user001", "SIM-001", {"SIM-001"}).value)
        print("用户 Namespace", [(item.key, item.value) for item in first.search(("users", "user001"))])
        try:
            read_device_memory(first, "user001", "SIM-001", {"SIM-002"})
        except PermissionError:
            print("未授权设备访问已拒绝")
        print("另一用户的记忆", first.search(("users", "user002")))
        assert read_device_memory(first, "user002", "SIM-001", {"SIM-001"}) is None

        with open_store(schema) as second:
            print("独立连接读取", second.get(user, "report_language").value)
            second.put(user, "report_language", {"language": "英文"})
            updated = first.get(user, "report_language")
            assert updated.value == {"language": "英文"}
            assert sum(item.key == "report_language" for item in first.search(user)) == 1
            print("同 Key 更新并跨实例可见", updated.value)
            first.put(user, "report_language", {"language": "中文"})
            second.put(user, "temporary_note", {"note": "删除验证"})
            second.delete(user, "temporary_note")
            assert first.get(user, "temporary_note") is None
            print("删除指定条目", first.get(user, "temporary_note"))

    with open_store(schema) as reopened:
        assert reopened.get(user, "report_language").value == {"language": "中文"}
        assert reopened.get(device, "temperature_anomaly").value["device_id"] == "SIM-001"
        print("全部 Store 关闭并重新打开", reopened.get(user, "report_language").value,
              reopened.get(device, "temperature_anomaly").value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "demo", "drop"))
    parser.add_argument("--schema")
    args = parser.parse_args()
    if args.action == "init":
        if args.schema:
            parser.error("init 自动生成新的 UUID Schema")
        print(initialize_schema())
        return
    schema = args.schema or os.getenv("LANGGRAPH_STORE_SCHEMA")
    if not schema:
        parser.error("请明确提供 --schema 或 LANGGRAPH_STORE_SCHEMA")
    if args.action == "demo":
        demonstrate(validate_schema(schema))
    else:
        remove_schema(validate_schema(schema))
        print("实验 Schema 已删除", schema)


if __name__ == "__main__":
    main()
