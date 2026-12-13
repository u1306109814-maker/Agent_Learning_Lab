"""SQLite 实验数据库的连接与初始化。"""

import sqlite3
from contextlib import closing
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "agent.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_connection(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """返回已开启外键检查的连接，调用方负责关闭。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, autocommit=sqlite3.LEGACY_TRANSACTION_CONTROL)
    try:
        # 外键设置仅对当前连接生效，必须先于事务执行。
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    except sqlite3.Error:
        conn.close()
        raise


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    """在同一事务内创建缺少的表，保留已有记录。"""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with closing(get_connection(db_path)) as conn:
        # executescript 可能先提交已有事务，所以把 BEGIN 放在脚本内部。
        # 连接上下文负责提交或回滚，closing 负责释放连接。
        with conn:
            conn.executescript("BEGIN;\n" + schema)


def main() -> None:
    """初始化默认数据库并列出实际存在的业务表。"""
    init_db()
    print(f"数据库初始化完成：{DEFAULT_DB_PATH}")
    with closing(get_connection()) as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_schema "
            "WHERE type = 'table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
        print("数据库中的表：" + "、".join(row[0] for row in tables))


if __name__ == "__main__":
    main()
