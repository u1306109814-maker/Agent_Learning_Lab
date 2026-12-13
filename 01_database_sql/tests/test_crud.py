"""CRUD 实验只操作 tmp_path 下的临时数据库。"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crud
from database import get_connection, init_db


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "crud.db"
    init_db(path)
    crud.create_user("u1", "张三", path)
    crud.create_user("u2", "李四", path)
    crud.create_task("t1", "u1", "dev1", path)
    crud.create_task("t2", "u2", "dev2", path)
    return path


def test_create_and_get_task(db: Path) -> None:
    crud.create_user("u3", "O'Brien", db)
    crud.create_task("t3", "u3", "dev3", db)
    with closing(get_connection(db)) as conn:
        row = conn.execute("SELECT username FROM users WHERE user_id = ?", ("u3",)).fetchone()
        assert row == ("O'Brien",)
    task = crud.get_task("t3", db)
    assert task is not None
    assert (task["task_id"], task["user_id"], task["device_id"]) == ("t3", "u3", "dev3")
    assert (task["status"], task["remaining_budget"]) == ("pending", 8)
    assert crud.get_task("missing", db) is None


def test_update_only_selected_task(db: Path) -> None:
    assert crud.update_task_status("t1", "running", db) == 1
    assert crud.update_task_status("missing", "failed", db) == 0
    assert crud.get_task("t1", db)["status"] == "running"
    assert crud.get_task("t2", db)["status"] == "pending"


def test_delete_by_record_id(db: Path) -> None:
    crud.add_tool_call("r1", "t1", "call1", "read", db)
    crud.add_tool_call("r2", "t2", "call1", "write", db)
    with closing(get_connection(db)) as conn:
        assert conn.execute(
            "SELECT task_id, tool_call_id, tool_name, status FROM tool_calls WHERE id = ?", ("r1",)
        ).fetchone() == ("t1", "call1", "read", "reserved")
    assert crud.delete_tool_call("r1", db) == 1
    assert crud.delete_tool_call("r1", db) == 0
    with closing(get_connection(db)) as conn:
        assert conn.execute("SELECT id FROM tool_calls").fetchall() == [("r2",)]


def test_user_history_order_and_limit(db: Path) -> None:
    crud.create_task("t3", "u1", "dev3", db)
    crud.create_task("t9", "u1", "dev9", db)
    # 最新的是其他用户的任务，最旧的任务 ID 最大，中间两条时间相同。
    with closing(get_connection(db)) as conn, conn:
        conn.executemany(
            "UPDATE diagnosis_tasks SET created_at = ? WHERE task_id = ?",
            [
                ("2026-01-02 00:00:00", "t1"),
                ("2026-01-03 00:00:00", "t2"),
                ("2026-01-02 00:00:00", "t3"),
                ("2026-01-01 00:00:00", "t9"),
            ],
        )
    rows = crud.list_user_tasks("u1", db_path=db)
    assert [row["task_id"] for row in rows] == ["t3", "t1", "t9"]
    assert crud.list_user_tasks("u1", 2, db) == rows[:2]
    assert crud.list_user_tasks("u1", 0, db) == []
    with pytest.raises(ValueError, match="limit"):
        crud.list_user_tasks("u1", -1, db)


def test_group_completed_tasks_by_user(db: Path) -> None:
    crud.create_task("t3", "u1", "dev3", db)
    crud.create_task("t4", "u1", "dev4", db)
    for task_id in ("t1", "t3"):
        crud.update_task_status(task_id, "completed", db)
    assert crud.count_completed_tasks(db) == [{"user_id": "u1", "completed_count": 2}]
    crud.update_task_status("t2", "completed", db)
    assert crud.count_completed_tasks(db) == [
        {"user_id": "u1", "completed_count": 2},
        {"user_id": "u2", "completed_count": 1},
    ]


def test_failed_tasks_with_usernames(db: Path) -> None:
    crud.create_task("t3", "u1", "dev3", db)
    crud.update_task_status("t1", "failed", db)
    crud.update_task_status("t2", "failed", db)
    rows = crud.list_failed_tasks(db)
    assert sorted((r["task_id"], r["username"]) for r in rows) == [
        ("t1", "张三"), ("t2", "李四")
    ]


def test_left_join_counts_tasks_without_calls(db: Path) -> None:
    crud.add_tool_call("r1", "t1", "call1", "read", db)
    crud.add_tool_call("r2", "t1", "call2", "read", db)
    assert crud.count_task_tool_calls(db) == [
        {"task_id": "t1", "tool_call_count": 2},
        {"task_id": "t2", "tool_call_count": 0},
    ]


def test_error_rolls_back_and_closes(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 在同一事务内先成功写入，再触发唯一冲突，检查前一次写入也被撤销。
    conn = get_connection(db)
    statements = []
    conn.set_trace_callback(statements.append)
    conn.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", ("u3", "王五"))
    with monkeypatch.context() as patch:
        patch.setattr(crud, "get_connection", lambda path: conn)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            crud.create_user("u4", "王五", db)
    assert "ROLLBACK" in statements
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")
    with closing(get_connection(db)) as reopened:
        assert reopened.execute("SELECT user_id FROM users ORDER BY user_id").fetchall() == [
            ("u1",), ("u2",)
        ]
