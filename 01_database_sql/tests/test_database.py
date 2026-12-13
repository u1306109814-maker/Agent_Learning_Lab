"""所有测试均使用 pytest 提供的临时目录。"""

import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

# 支持从工程根目录或实验目录运行测试。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import database
from database import get_connection, init_db

USER = "INSERT INTO users (user_id, username) VALUES (?, ?)"
TASK = "INSERT INTO diagnosis_tasks (task_id, user_id, device_id) VALUES (?, ?, ?)"
CALL = "INSERT INTO tool_calls (id, task_id, tool_call_id, tool_name) VALUES (?, ?, ?, ?)"
APPROVAL = "INSERT INTO approval_records (approval_id, task_id) VALUES (?, ?)"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """准备一组关联数据，各测试使用独立的数据库文件。"""
    path = tmp_path / "test.db"
    init_db(path)
    with closing(get_connection(path)) as conn:
        with conn:
            conn.execute(USER, ("u1", "张三"))
            conn.execute(TASK, ("t1", "u1", "dev1"))
            conn.execute(CALL, ("c1", "t1", "call1", "read"))
            conn.execute(APPROVAL, ("a1", "t1"))
        yield conn


def test_repeat_init_preserves_data(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "test.db"
    init_db(path)
    with closing(get_connection(path)) as conn:
        with conn:
            conn.execute(USER, ("u1", "张三"))
    init_db(path)
    with closing(get_connection(path)) as conn:
        tables = conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        assert {row[0] for row in tables} == {
            "users", "diagnosis_tasks", "tool_calls", "approval_records"
        }
        assert conn.execute("SELECT user_id, username FROM users").fetchall() == [("u1", "张三")]


def test_init_failure_rolls_back_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "broken.db"
    script = tmp_path / "broken.sql"
    # 先成功建表，再故意重复建表，验证第一条语句也被撤销。
    script.write_text("CREATE TABLE probe (id INTEGER);\n" * 2, encoding="utf-8")
    monkeypatch.setattr(database, "SCHEMA_PATH", script)
    connection = get_connection(path)
    monkeypatch.setattr(database, "get_connection", lambda db_path: connection)
    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        init_db(path)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")
    with closing(get_connection(path)) as reopened:
        assert reopened.execute("SELECT name FROM sqlite_schema").fetchall() == []


def test_foreign_keys_per_connection(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    for _ in range(2):
        with closing(get_connection(path)) as conn:
            assert not conn.in_transaction
            assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_defaults(db: sqlite3.Connection) -> None:
    task = db.execute("SELECT status, remaining_budget FROM diagnosis_tasks").fetchone()
    assert task == ("pending", 8)
    assert db.execute("SELECT status, result FROM tool_calls").fetchone() == ("reserved", None)
    assert db.execute("SELECT status FROM approval_records").fetchone() == ("pending",)
    timestamps = db.execute("""
        SELECT created_at FROM users
        UNION ALL SELECT created_at FROM diagnosis_tasks
        UNION ALL SELECT created_at FROM tool_calls
        UNION ALL SELECT created_at FROM approval_records
    """).fetchall()
    assert len(timestamps) == 4
    for (created_at,) in timestamps:
        datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")


@pytest.mark.parametrize(("sql", "params", "constraint"), [
    (USER, ("u1", "李四"), "PRIMARYKEY"),
    (TASK, ("t1", "u1", "dev2"), "PRIMARYKEY"),
    (CALL, ("c1", "t1", "call2", "read"), "PRIMARYKEY"),
    (APPROVAL, ("a1", "t1"), "PRIMARYKEY"),
    (USER, ("u2", "张三"), "UNIQUE"),
    (CALL, ("c2", "t1", "call1", "write"), "UNIQUE"),
    (TASK, ("t2", "missing", "dev1"), "FOREIGNKEY"),
    (CALL, ("c2", "missing", "call2", "read"), "FOREIGNKEY"),
    (APPROVAL, ("a2", "missing"), "FOREIGNKEY"),
    (USER, (None, "李四"), "NOTNULL"),
    (USER, ("u2", None), "NOTNULL"),
    (TASK, (None, "u1", "dev2"), "NOTNULL"),
    (TASK, ("t2", None, "dev2"), "NOTNULL"),
    (TASK, ("t2", "u1", None), "NOTNULL"),
    (CALL, (None, "t1", "call2", "read"), "NOTNULL"),
    (CALL, ("c2", None, "call2", "read"), "NOTNULL"),
    (CALL, ("c2", "t1", None, "read"), "NOTNULL"),
    (CALL, ("c2", "t1", "call2", None), "NOTNULL"),
    (APPROVAL, (None, "t1"), "NOTNULL"),
    (APPROVAL, ("a2", None), "NOTNULL"),
])
def test_invalid_insert(
    db: sqlite3.Connection, sql: str, params: tuple, constraint: str
) -> None:
    with pytest.raises(sqlite3.IntegrityError) as error:
        db.execute(sql, params)
    assert error.value.sqlite_errorname == "SQLITE_CONSTRAINT_" + constraint


def test_call_id_can_repeat_in_another_task(db: sqlite3.Connection) -> None:
    db.execute(TASK, ("t2", "u1", "dev2"))
    db.execute(CALL, ("c2", "t2", "call1", "read"))
    assert db.execute("SELECT COUNT(*) FROM tool_calls").fetchone() == (2,)


@pytest.mark.parametrize("budget", [-1, 1.5, "invalid"])
def test_budget_check(db: sqlite3.Connection, budget: int | float | str) -> None:
    sql = "UPDATE diagnosis_tasks SET remaining_budget = ?"
    db.execute(sql, (0,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(sql, (budget,))
    assert db.execute("SELECT remaining_budget FROM diagnosis_tasks").fetchone() == (0,)


@pytest.mark.parametrize(("sql", "allowed"), [
    ("UPDATE diagnosis_tasks SET status = ?",
     ("pending", "running", "completed", "failed", "cancelled", "pending_approval")),
    ("UPDATE tool_calls SET status = ?",
     ("reserved", "executing", "success", "failed", "unknown", "cancelled")),
    ("UPDATE approval_records SET status = ?",
     ("pending", "approved", "rejected", "executing", "completed", "failed", "unknown")),
])
def test_status_constraints(
    db: sqlite3.Connection, sql: str, allowed: tuple[str, ...]
) -> None:
    for status in allowed:
        db.execute(sql, (status,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        db.execute(sql, ("invalid",))
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        db.execute(sql, (None,))


@pytest.mark.parametrize("sql", [
    "UPDATE users SET created_at = NULL",
    "UPDATE diagnosis_tasks SET created_at = NULL",
    "UPDATE diagnosis_tasks SET remaining_budget = NULL",
    "UPDATE tool_calls SET created_at = NULL",
    "UPDATE approval_records SET created_at = NULL",
])
def test_explicit_null_does_not_use_default(db: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
        db.execute(sql)
