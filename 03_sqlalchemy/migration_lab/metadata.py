"""构建独立的结构比较目标，保持原有 ORM Metadata 不变。"""

from sqlalchemy import Column, Integer, MetaData, text

if "." in __package__:
    from ..models import Base
else:
    from models import Base


def target_metadata(schema: str) -> MetaData:
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata, schema=schema)
    metadata.tables[f"{schema}.diagnosis_tasks"].append_column(
        Column("version", Integer, nullable=False, server_default=text("1"))
    )
    return metadata
