"""在独立 UUID Schema 执行 Alembic 实验，结束后核验清理。"""

import argparse
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.operations import ops
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, inspect, select
from sqlalchemy.schema import CreateSchema, DropSchema, DropTable

if __package__:
    from . import connection_demo, models
    from .migration_lab.metadata import target_metadata
    from .orm_model_demo import verify_schema_removed
else:
    import connection_demo
    import models
    from migration_lab.metadata import target_metadata
    from orm_model_demo import verify_schema_removed

LAB = Path(__file__).resolve().parent / "migration_lab"
INITIAL = "0001"
VERSIONED = "0002"


@contextmanager
def migration_lab(password: str, script_dir: Path = LAB):
    schema = f"alembic_lab_{uuid4().hex}"
    engine = connection_demo.create_lab_engine(password, application_name=schema)
    pool = engine.pool
    try:
        with engine.begin() as conn:
            conn.execute(CreateSchema(schema))
        try:
            with engine.connect() as conn:
                conn.info["alembic_lab_schema"] = schema
                try:
                    config = Config(script_dir / "alembic.ini")
                    config.attributes.update(
                        schema=schema, connection=conn, target_metadata=target_metadata(schema)
                    )
                    yield config, engine, schema
                finally:
                    conn.info.pop("alembic_lab_schema", None)
        finally:
            with engine.begin() as conn:
                for name in ("approval_records", "tool_calls", "diagnosis_tasks", "users", "alembic_version"):
                    conn.execute(DropTable(Table(name, MetaData(), schema=schema), if_exists=True))
                conn.execute(DropSchema(schema))
            if pool.checkedout():
                raise AssertionError("迁移实验仍有借出连接")
            verify_schema_removed(password, schema)
    finally:
        engine.dispose()
        if pool.checkedout() or pool.checkedin():
            raise AssertionError("迁移实验连接池未释放")


def current_revision(engine, schema):
    with engine.connect() as conn:
        return MigrationContext.configure(conn, opts={"version_table_schema": schema}).get_current_revision()


def seed(engine, schema):
    """沿用原有表定义进行 DML，四张表的 DDL 全由迁移负责。"""
    with engine.begin() as conn:
        conn.execution_options(schema_translate_map={None: schema})
        conn.execute(models.User.__table__.insert(), {"user_id": "U001", "username": "迁移用户"})
        conn.execute(models.DiagnosisTask.__table__.insert(), [
            {"task_id": "T001", "user_id": "U001", "status": "running", "remaining_budget": 5},
            {"task_id": "T002", "user_id": "U001", "status": "completed", "remaining_budget": 2},
        ])
        conn.execute(models.ToolCall.__table__.insert(), {
            "id": "C001", "task_id": "T001", "tool_call_id": "read",
            "tool_args": {"channels": [1, 2]}, "tool_result": {"value": 7}, "status": "success",
        })
        conn.execute(models.ApprovalRecord.__table__.insert(), {
            "approval_id": "A001", "task_id": "T001", "status": "approved",
        })


def snapshot(engine, schema):
    with engine.connect().execution_options(schema_translate_map={None: schema}) as conn:
        return {
            table.name: [dict(row) for row in conn.execute(
                select(table).order_by(*table.primary_key.columns)
            ).mappings()]
            for table in models.Base.metadata.sorted_tables
        }


def versions(engine, schema):
    task = target_metadata(schema).tables[f"{schema}.diagnosis_tasks"]
    with engine.connect() as conn:
        return dict(conn.execute(select(task.c.task_id, task.c.version)).tuples().all())


def generate_version(config):
    """只接受增删 version 的自动生成结果，其他差异中止生成。"""
    schema = config.attributes["schema"]

    def validate(context, revision, directives):
        (script,) = directives
        (upgrade,) = script.upgrade_ops.ops
        (downgrade,) = script.downgrade_ops.ops
        for group in (upgrade, downgrade):
            if not isinstance(group, ops.ModifyTableOps) or (group.schema, group.table_name) != (
                schema, "diagnosis_tasks"
            ):
                raise RuntimeError("检测到非预期的迁移目标")
        (add,) = upgrade.ops
        (drop,) = downgrade.ops
        if not (
            isinstance(add, ops.AddColumnOp)
            and add.column.name == "version"
            and not add.column.nullable
            and isinstance(drop, ops.DropColumnOp)
            and drop.column_name == "version"
        ):
            raise RuntimeError("检测到非预期的结构变更")

    return command.revision(
        config, message="add task version", autogenerate=True, rev_id=VERSIONED,
        process_revision_directives=validate,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate-version", action="store_true", help="仅在只有初始 revision 时生成 0002")
    args = parser.parse_args()
    password = connection_demo.read_password()
    with migration_lab(password) as (config, engine, schema):
        script_dir = ScriptDirectory.from_config(config)
        if args.generate_version and script_dir.get_heads() != [INITIAL]:
            parser.error("生成要求迁移目录只有初始 revision")
        command.upgrade(config, INITIAL)
        if args.generate_version:
            generate_version(config)
        else:
            command.current(config, verbose=True)
            command.history(config)
            command.heads(config)
            seed(engine, schema)
            original = snapshot(engine, schema)
            print("初始版本", current_revision(engine, schema),
                  "各表记录数", {name: len(rows) for name, rows in original.items()})
            command.upgrade(config, "head")
            assert snapshot(engine, schema) == original
            print("升级", current_revision(engine, schema), versions(engine, schema))
            task = target_metadata(schema).tables[f"{schema}.diagnosis_tasks"]
            with engine.begin() as conn:
                conn.execute(task.insert().values(task_id="T003", user_id="U001"))
                conn.execute(task.update().where(task.c.task_id == "T001").values(version=5))
            updated = snapshot(engine, schema)
            print("验证新任务默认值并更新旧任务", versions(engine, schema))
            command.downgrade(config, "-1")
            assert "version" not in {c["name"] for c in inspect(engine).get_columns("diagnosis_tasks", schema)}
            assert snapshot(engine, schema) == updated
            print("回退", current_revision(engine, schema), "旧业务数据和新增任务均保留")
            command.upgrade(config, "head")
            assert versions(engine, schema) == {"T001": 1, "T002": 1, "T003": 1}
            assert snapshot(engine, schema) == updated
            command.upgrade(config, "head")
            command.check(config)
            command.current(config)
            print("再次升级并重复升级", current_revision(engine, schema), versions(engine, schema))
    print("已清理", schema)


if __name__ == "__main__":
    main()
