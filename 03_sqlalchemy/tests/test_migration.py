"""对真实 PostgreSQL 验证迁移脚本、数据保留与清理。"""

from importlib import import_module
from pathlib import Path
from shutil import copy2

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Integer, inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_sqlalchemy.migration_demo")


@pytest.fixture
def lab(demo, postgres_password):
    with demo.migration_lab(postgres_password) as resources:
        yield resources


def task_table(demo, schema):
    return demo.target_metadata(schema).tables[f"{schema}.diagnosis_tasks"]


def test_initial_migration_matches_models(demo, lab):
    config, engine, schema = lab
    command.upgrade(config, demo.INITIAL)
    inspector = inspect(engine)
    originals = demo.models.Base.metadata.tables
    assert set(inspector.get_table_names(schema)) == {*originals, "alembic_version"}
    assert demo.current_revision(engine, schema) == "0001"
    for name, model in originals.items():
        columns = inspector.get_columns(name, schema)
        assert {col["name"]: col["nullable"] for col in columns} == {
            col.name: col.nullable for col in model.columns
        }
        assert inspector.get_pk_constraint(name, schema)["name"] == model.primary_key.name
        for reflect, kind in (
            (inspector.get_foreign_keys, "ForeignKeyConstraint"),
            (inspector.get_unique_constraints, "UniqueConstraint"),
            (inspector.get_check_constraints, "CheckConstraint"),
        ):
            assert {c["name"] for c in reflect(name, schema)} == {
                c.name for c in model.constraints if type(c).__name__ == kind
            }
        assert all(key["referred_schema"] == schema for key in inspector.get_foreign_keys(name, schema))
    calls = inspector.get_columns("tool_calls", schema)
    assert {c["name"] for c in calls if isinstance(c["type"], JSONB)} == {"tool_args", "tool_result"}
    indexes = {i["name"]: i for i in inspector.get_indexes("diagnosis_tasks", schema)}
    assert set(indexes) == {"ix_diagnosis_tasks_user_created_desc", "ix_diagnosis_tasks_user_status"}
    assert indexes["ix_diagnosis_tasks_user_created_desc"]["column_sorting"]["created_at"] == ("desc",)
    assert indexes["ix_diagnosis_tasks_user_status"]["column_names"] == ["user_id", "status"]


def test_autogenerate_in_separate_script_directory(demo, postgres_password, tmp_path):
    for name in ("alembic.ini", "env.py", "script.py.mako"):
        copy2(demo.LAB / name, tmp_path / name)
    scripts = tmp_path / "versions"
    scripts.mkdir()
    copy2(demo.LAB / "versions/0001_initial.py", scripts)
    with demo.migration_lab(postgres_password, tmp_path) as (config, engine, schema):
        command.upgrade(config, "0001")
        demo.seed(engine, schema)
        original = demo.snapshot(engine, schema)
        revision = demo.generate_version(config)
        assert Path(revision.path).parent == scripts
        assert (revision.revision, revision.down_revision) == ("0002", "0001")
        command.upgrade(config, "head")
        assert demo.versions(engine, schema) == {"T001": 1, "T002": 1}
        assert demo.snapshot(engine, schema) == original
        command.downgrade(config, "-1")
        assert "version" not in {c["name"] for c in inspect(engine).get_columns("diagnosis_tasks", schema)}
        assert demo.snapshot(engine, schema) == original


def test_upgrade_keeps_rows_default_and_constraints(demo, lab):
    config, engine, schema = lab
    command.upgrade(config, "0001")
    demo.seed(engine, schema)
    original = demo.snapshot(engine, schema)
    assert {name: len(rows) for name, rows in original.items()} == {
        "users": 1, "diagnosis_tasks": 2, "tool_calls": 1, "approval_records": 1,
    }
    command.upgrade(config, "head")
    assert demo.snapshot(engine, schema) == original
    assert demo.current_revision(engine, schema) == "0002"
    version = next(c for c in inspect(engine).get_columns("diagnosis_tasks", schema) if c["name"] == "version")
    assert isinstance(version["type"], Integer) and version["nullable"] is False
    assert version["default"] == "1"
    task = task_table(demo, schema)
    calls = demo.target_metadata(schema).tables[f"{schema}.tool_calls"]
    with engine.begin() as conn:
        conn.execute(task.insert().values(task_id="T003", user_id="U001"))
        for statement, code, constraint in (
            (task.insert().values(task_id="T004", user_id="U001", version=None), "23502", None),
            (task.insert().values(task_id="T004", user_id="missing"), "23503", "fk_diagnosis_tasks_user"),
            (task.update().values(remaining_budget=-1), "23514", "ck_diagnosis_tasks_budget"),
            (calls.insert().values(id="C002", task_id="T001", tool_call_id="read", tool_args={}),
             "23505", "uq_tool_calls_task_call"),
        ):
            with pytest.raises(IntegrityError) as caught, conn.begin_nested():
                conn.execute(statement)
            orig = caught.value.orig
            assert (orig.sqlstate, orig.diag.constraint_name) == (code, constraint)
    assert demo.versions(engine, schema) == {"T001": 1, "T002": 1, "T003": 1}
    assert len(inspect(engine).get_indexes("diagnosis_tasks", schema)) == 2


def test_downgrade_to_initial_keeps_business_data(demo, lab):
    config, engine, schema = lab
    command.upgrade(config, "head")
    demo.seed(engine, schema)
    original = demo.snapshot(engine, schema)
    command.downgrade(config, "-1")
    assert demo.current_revision(engine, schema) == "0001"
    assert "version" not in {c["name"] for c in inspect(engine).get_columns("diagnosis_tasks", schema)}
    assert demo.snapshot(engine, schema) == original


def test_reupgrade_reinitializes_dropped_version(demo, lab):
    config, engine, schema = lab
    command.upgrade(config, "head")
    demo.seed(engine, schema)
    original = demo.snapshot(engine, schema)
    task = task_table(demo, schema)
    with engine.begin() as conn:
        conn.execute(task.update().where(task.c.task_id == "T001").values(version=5))
    assert demo.versions(engine, schema) == {"T001": 5, "T002": 1}
    command.downgrade(config, "-1")
    command.upgrade(config, "head")
    assert demo.current_revision(engine, schema) == "0002"
    assert demo.versions(engine, schema) == {"T001": 1, "T002": 1}
    assert demo.snapshot(engine, schema) == original


def test_linear_chain_repeated_upgrade_and_metadata_check(demo, lab):
    config, engine, schema = lab
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["0002"]
    assert [(r.revision, r.down_revision) for r in scripts.walk_revisions()] == [
        ("0002", "0001"), ("0001", None),
    ]
    command.upgrade(config, "head")
    demo.seed(engine, schema)
    original = demo.snapshot(engine, schema)
    task = task_table(demo, schema)
    with engine.begin() as conn:
        conn.execute(task.update().where(task.c.task_id == "T001").values(version=5))
    command.upgrade(config, "head")
    command.check(config)
    command.current(config)
    command.history(config)
    command.heads(config)
    assert demo.versions(engine, schema) == {"T001": 5, "T002": 1}
    assert demo.snapshot(engine, schema) == original
    assert demo.current_revision(engine, schema) == "0002"


def test_schema_isolation_rejection_and_cleanup(demo, lab, postgres_password):
    config, engine, schema = lab

    class InterruptedLab(Exception):
        pass

    with pytest.raises(InterruptedLab), demo.migration_lab(postgres_password) as (other, other_engine, other_schema):
        command.upgrade(other, "0001")
        demo.seed(other_engine, other_schema)
        original = demo.snapshot(other_engine, other_schema)
        with pytest.raises(RuntimeError, match="绑定本次"):
            command.upgrade(Config(demo.LAB / "alembic.ini"), "head")
        for invalid_schema in ("public", other_schema):
            config.attributes["schema"] = invalid_schema
            try:
                with pytest.raises(RuntimeError, match="绑定本次"):
                    command.upgrade(config, "head")
            finally:
                config.attributes["schema"] = schema
        command.upgrade(config, "head")
        command.check(config)
        assert demo.current_revision(engine, schema) == "0002"
        assert demo.current_revision(other_engine, other_schema) == "0001"
        assert demo.snapshot(other_engine, other_schema) == original
        raise InterruptedLab()

    assert not inspect(engine).has_schema(other_schema)
    assert other_engine.pool.checkedout() == other_engine.pool.checkedin() == 0
