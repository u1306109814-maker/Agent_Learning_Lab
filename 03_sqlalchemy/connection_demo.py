"""通过 SQLAlchemy 2.x 和现有 Psycopg 驱动查询本机 PostgreSQL。"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy
from sqlalchemy import URL, create_engine, text


def read_password() -> str:
    """按文件路径复用 PostgreSQL 实验的密码读取逻辑。"""
    source = Path(__file__).resolve().parents[1] / "02_postgresql" / "connection_demo.py"
    spec = spec_from_file_location("_postgresql_lab_connection", source)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_password()


def create_lab_engine(password: str, *, application_name: str | None = None, **pool_options):
    """为实验库创建同步 Engine，可选连接标记及连接池配置。"""
    url = URL.create(
        "postgresql+psycopg",
        host="127.0.0.1",
        port=5432,
        database="agent_lab",
        username="agent_user",
        password=password,
    )
    connect_args = {"connect_timeout": 5}
    if application_name is not None:
        connect_args["application_name"] = application_name
    return create_engine(url, connect_args=connect_args, **pool_options)


def query_database(password: str) -> tuple[int, str, str, str]:
    """查询探测值、数据库、用户及服务端版本，退出时释放连接和 Engine。"""
    engine = create_lab_engine(password)
    try:
        with engine.connect() as conn:
            probe = conn.execute(text("SELECT 1")).scalar_one()
            database, user, version = conn.execute(
                text("SELECT current_database(), current_user, version()")
            ).one()
            return probe, database, user, version
    finally:
        engine.dispose()


def main() -> None:
    """连接真实实验库并显示查询结果，凭据只用于建立连接。"""
    probe, database, user, version = query_database(read_password())
    print(f"SQLAlchemy {sqlalchemy.__version__}")
    print(f"SELECT 1 = {probe}")
    print(f"database = {database}")
    print(f"user = {user}")
    print(version)


if __name__ == "__main__":
    main()
