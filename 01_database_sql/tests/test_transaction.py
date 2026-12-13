"""每次断言都通过新连接读取临时数据库的最终状态。"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import transaction_demo as demo
from database import get_connection, init_db


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "transaction.db"
    init_db(path)
    with closing(get_connection(path)) as conn, conn:
        conn.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", ("u1", "张三"))
        conn.executemany(
            """INSERT INTO diagnosis_tasks (task_id, user_id, device_id, status, remaining_budget)
               VALUES (?, ?, ?, ?, ?)""",
            [
                ("t1", "u1", "dev1", "running", 2),
                ("t2", "u1", "dev2", "running", 0),
                ("t3", "u1", "dev3", "pending", 8),
            ],
        )
    return path


def snapshot(path: Path) -> tuple[dict, list]:
    with closing(get_connection(path)) as conn:
        budgets = dict(conn.execute("SELECT task_id, remaining_budget FROM diagnosis_tasks"))
        calls = conn.execute(
            "SELECT id, task_id, tool_call_id, tool_name, status FROM tool_calls ORDER BY id"
        ).fetchall()
    return budgets, calls


def test_commit_reservation(db: Path) -> None:
    assert demo.reserve_tool_call("t1", "r1", "call1", "read", db) == "reserved"
    assert snapshot(db) == (
        {"t1": 1, "t2": 0, "t3": 8},
        [("r1", "t1", "call1", "read", "reserved")],
    )


@pytest.mark.parametrize(("task_id", "reason"), [
    ("t2", "insufficient_budget"),
    ("missing", "task_not_found"),
    ("t3", "task_not_running"),
])
def test_rejection_leaves_data_unchanged(db: Path, task_id: str, reason: str) -> None:
    before = snapshot(db)
    assert demo.reserve_tool_call(task_id, "r1", "call1", "read", db) == reason
    assert snapshot(db) == before


@pytest.mark.parametrize(("record_id", "call_id", "error_name"), [
    ("r2", "call1", "SQLITE_CONSTRAINT_UNIQUE"),
    ("r1", "call2", "SQLITE_CONSTRAINT_PRIMARYKEY"),
])
def test_insert_failure_restores_budget(
    db: Path, record_id: str, call_id: str, error_name: str
) -> None:
    demo.reserve_tool_call("t1", "r1", "call1", "read", db)
    before = snapshot(db)
    assert before[0]["t1"] == 1
    with pytest.raises(sqlite3.IntegrityError) as error:
        demo.reserve_tool_call("t1", record_id, call_id, "write", db)
    assert error.value.sqlite_errorname == error_name
    assert snapshot(db) == before


def test_error_rolls_back_closes_and_allows_retry(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    demo.reserve_tool_call("t1", "r1", "call1", "read", db)
    before = snapshot(db)
    conn = get_connection(db)
    statements = []
    conn.set_trace_callback(statements.append)
    with monkeypatch.context() as patch:
        patch.setattr(demo, "get_connection", lambda path: conn)
        with pytest.raises(sqlite3.IntegrityError):
            demo.reserve_tool_call("t1", "r2", "call1", "read", db)
    # 同一连接上必须先扣减、再尝试插入，最后显式发生回滚。
    assert [sql.split()[0] for sql in statements] == ["BEGIN", "UPDATE", "INSERT", "ROLLBACK"]
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")
    assert snapshot(db) == before

    demo.reserve_tool_call("t1", "r2", "call2", "write", db)
    budgets, calls = snapshot(db)
    assert budgets["t1"] == 0
    assert calls == [
        ("r1", "t1", "call1", "read", "reserved"),
        ("r2", "t1", "call2", "write", "reserved"),
    ]
