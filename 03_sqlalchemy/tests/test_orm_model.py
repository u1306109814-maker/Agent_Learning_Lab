"""断言真实 PostgreSQL 的 ORM 结构、约束、映射和查询次数。"""

from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def orm_demo(monkeypatch, postgres_password):
    """通过已有集成开关后加载 ORM 实验。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_sqlalchemy.orm_model_demo")


@pytest.fixture
def model_schema(orm_demo, postgres_password):
    """为每个测试建立独立 Schema，并用新连接确认它已清理。"""
    with orm_demo.experiment_schema(postgres_password) as (engine, schema):
        yield engine, schema
    orm_demo.verify_schema_removed(postgres_password, schema)


def test_reflected_model_and_cleanup(orm_demo, postgres_password):
    """核对真实 DDL，并验证退出发生异常时也清理本轮 Schema。"""
    with pytest.raises(RuntimeError, match="模拟验收中断"):
        with orm_demo.experiment_schema(postgres_password) as (engine, schema):
            structure = orm_demo.inspect_structure(engine, schema)
            assert set(structure) == {"users", "diagnosis_tasks", "tool_calls", "approval_records"}
            users, tasks = structure["users"], structure["diagnosis_tasks"]
            calls, approvals = structure["tool_calls"], structure["approval_records"]
            for name, key in [("users", "user_id"), ("diagnosis_tasks", "task_id"),
                              ("tool_calls", "id"), ("approval_records", "approval_id")]:
                assert structure[name]["pk"]["name"] == f"pk_{name}"
                assert structure[name]["pk"]["constrained_columns"] == [key]
                assert structure[name]["columns"][key] == ("TEXT", False)
            assert users["columns"]["username"] == ("TEXT", False)
            assert users["unique"][0]["name"] == "uq_users_username"
            assert tasks["columns"]["remaining_budget"] == ("INTEGER", False)
            assert tasks["columns"]["created_at"] == ("TIMESTAMP WITH TIME ZONE", False)
            assert calls["columns"]["tool_args"] == ("JSONB", False)
            assert calls["columns"]["tool_result"] == ("JSONB", True)
            assert calls["unique"][0]["name"] == "uq_tool_calls_task_call"
            assert calls["unique"][0]["column_names"] == ["task_id", "tool_call_id"]
            for table, field, target, key, name in [
                (tasks, "user_id", "users", "user_id", "fk_diagnosis_tasks_user"),
                (calls, "task_id", "diagnosis_tasks", "task_id", "fk_tool_calls_task"),
                (approvals, "task_id", "diagnosis_tasks", "task_id", "fk_approval_records_task"),
            ]:
                fk, = table["fk"]
                assert fk["name"] == name
                assert fk["constrained_columns"] == [field]
                assert (fk["referred_schema"], fk["referred_table"], fk["referred_columns"]) == (schema, target, [key])
                assert table["columns"][field] == ("TEXT", False)
                assert table["columns"]["status"] == ("TEXT", False)
            indexes = {index["name"]: index for index in tasks["indexes"]}
            created = indexes["ix_diagnosis_tasks_user_created_desc"]
            assert created["column_names"] == ["user_id", "created_at"]
            assert "desc" in created["column_sorting"]["created_at"]
            assert indexes["ix_diagnosis_tasks_user_status"]["column_names"] == ["user_id", "status"]
            assert {check["name"] for check in tasks["checks"]} == {"ck_diagnosis_tasks_status", "ck_diagnosis_tasks_budget"}
            assert {check["name"] for check in calls["checks"]} == {"ck_tool_calls_status"}
            assert {check["name"] for check in approvals["checks"]} == {"ck_approval_records_status"}
            raise RuntimeError("模拟验收中断")
    orm_demo.verify_schema_removed(postgres_password, schema)


def test_database_constraints(orm_demo, model_schema):
    """核对真实错误码和约束名，失败后原数据仍可读且未改变。"""
    engine, schema = model_schema
    orm_demo.seed_example(engine)
    before = orm_demo.read_example(engine)
    expected = {
        "duplicate_pk": ("23505", "pk_users"),
        "duplicate_username": ("23505", "uq_users_username"),
        "missing_user": ("23503", "fk_diagnosis_tasks_user"),
        "missing_tool_task": ("23503", "fk_tool_calls_task"),
        "missing_approval_task": ("23503", "fk_approval_records_task"),
        "negative_budget": ("23514", "ck_diagnosis_tasks_budget"),
        "bad_task_status": ("23514", "ck_diagnosis_tasks_status"),
        "bad_tool_status": ("23514", "ck_tool_calls_status"),
        "bad_approval_status": ("23514", "ck_approval_records_status"),
        "null_username": ("23502", "username"),
        "duplicate_call": ("23505", "uq_tool_calls_task_call"),
    }
    assert orm_demo.check_constraints(engine) == {
        label: (*error, schema) for label, error in expected.items()
    }
    assert orm_demo.read_example(engine) == before
    assert before["budget"] == 0
    assert before["same_call"] == [("T001", "read"), ("T002", "read")]


def test_round_trip_and_relationships(orm_demo, model_schema):
    """核对内存双向同步及新 Session 中的关联和类型往返。"""
    engine, _ = model_schema
    expected = {"user_tasks": True, "task_calls": True, "task_approvals": True}
    assert orm_demo.seed_example(engine) == expected
    result = orm_demo.read_example(engine)
    assert result["relationships"] == expected
    assert result["task_ids"] == ["T001", "T002"]
    assert result["created_at"].utcoffset() is not None
    assert result["created_at"] == orm_demo.EXAMPLE_TIME
    assert result["tool_args"] == orm_demo.EXAMPLE_ARGS
    assert type(result["tool_args"]["次数"]) is int
    assert result["tool_args"]["启用"] is True
    assert result["tool_results"] == (None, None)
    assert result["json_types"] == {"C001": (True, None), "C002": (False, "null")}


def test_n_plus_one(orm_demo, model_schema):
    """对照两个新 Session 的查询结果及实际 SELECT 数量。"""
    engine, _ = model_schema
    (lazy_count, lazy_rows), (selectin_count, selectin_rows) = orm_demo.compare_loading(engine)
    assert (lazy_count, selectin_count) == (11, 2)
    assert lazy_rows == selectin_rows
    assert len(lazy_rows) == 10
    assert all(len(tasks) == 3 for _, tasks in lazy_rows)
