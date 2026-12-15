"""只接受迁移运行器已创建并绑定的 PostgreSQL UUID Schema。"""

import re

from alembic import context
from sqlalchemy import text

config = context.config
connection = config.attributes.get("connection")
schema = config.attributes.get("schema")
if (
    context.is_offline_mode()
    or connection is None
    or connection.dialect.name != "postgresql"
    or not isinstance(schema, str)
    or re.fullmatch(r"alembic_lab_[0-9a-f]{32}", schema) is None
    or connection.info.get("alembic_lab_schema") != schema
):
    raise RuntimeError("必须通过 migration_demo 绑定本次创建的实验 Schema")

metadata = config.attributes["target_metadata"]


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == schema
    if type_ == "table":
        return (
            parent_names["schema_name"] == schema
            and parent_names["schema_qualified_table_name"] in metadata.tables
        )
    return True


with connection.begin():
    connection.execute(text("SET LOCAL search_path TO pg_catalog"))
    context.configure(
        connection=connection,
        target_metadata=metadata,
        include_schemas=True,
        include_name=include_name,
        version_table_schema=schema,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()
