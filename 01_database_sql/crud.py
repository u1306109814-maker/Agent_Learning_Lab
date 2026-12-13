"""基础 SQL 实验。调用前先初始化数据库，这些函数不负责用户授权。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from database import DEFAULT_DB_PATH, get_connection


@contextmanager
def _connection(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """每次操作独立连接，正常提交，异常回滚并向外传播，最后关闭连接。"""
    with closing(get_connection(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            yield conn


def create_user(user_id: str, username: str, db_path: str | Path = DEFAULT_DB_PATH) -> None:
    with _connection(db_path) as conn:
        conn.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", (user_id, username))


def create_task(
    task_id: str, user_id: str, device_id: str, db_path: str | Path = DEFAULT_DB_PATH
) -> None:
    """状态、预算和创建时间使用表中定义的默认值。"""
    with _connection(db_path) as conn:
        conn.execute(
            "INSERT INTO diagnosis_tasks (task_id, user_id, device_id) VALUES (?, ?, ?)",
            (task_id, user_id, device_id),
        )


def get_task(task_id: str, db_path: str | Path = DEFAULT_DB_PATH) -> dict | None:
    with _connection(db_path) as conn:
        row = conn.execute("SELECT * FROM diagnosis_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row) if row is not None else None


def update_task_status(
    task_id: str, status: str, db_path: str | Path = DEFAULT_DB_PATH
) -> int:
    """返回匹配的任务数，任务不存在时返回 0。"""
    with _connection(db_path) as conn:
        return conn.execute(
            "UPDATE diagnosis_tasks SET status = ? WHERE task_id = ?", (status, task_id)
        ).rowcount


def add_tool_call(
    record_id: str, task_id: str, tool_call_id: str, tool_name: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    """record_id 是表主键，tool_call_id 只在同一任务内唯一。"""
    with _connection(db_path) as conn:
        conn.execute(
            "INSERT INTO tool_calls (id, task_id, tool_call_id, tool_name) VALUES (?, ?, ?, ?)",
            (record_id, task_id, tool_call_id, tool_name),
        )


def delete_tool_call(record_id: str, db_path: str | Path = DEFAULT_DB_PATH) -> int:
    """按记录主键删除，返回删除行数。"""
    with _connection(db_path) as conn:
        return conn.execute("DELETE FROM tool_calls WHERE id = ?", (record_id,)).rowcount


def list_user_tasks(
    user_id: str, limit: int = 10, db_path: str | Path = DEFAULT_DB_PATH
) -> list[dict]:
    """按创建时间倒序，同一秒内按任务 ID 倒序。"""
    # SQLite 将负数 LIMIT 解释为不限制行数。
    if type(limit) is not int or limit < 0:
        raise ValueError("limit 必须是非负整数")
    with _connection(db_path) as conn:
        rows = conn.execute(
            """SELECT * FROM diagnosis_tasks
               WHERE user_id = ?
               ORDER BY created_at DESC, task_id DESC
               LIMIT ?""",
            (user_id, limit),
        )
        return [dict(row) for row in rows]


def count_completed_tasks(db_path: str | Path = DEFAULT_DB_PATH) -> list[dict]:
    """只列出有已完成任务的用户。"""
    with _connection(db_path) as conn:
        rows = conn.execute(
            """SELECT user_id, COUNT(*) AS completed_count
               FROM diagnosis_tasks
               WHERE status = ?
               GROUP BY user_id
               ORDER BY user_id""",
            ("completed",),
        )
        return [dict(row) for row in rows]


def list_failed_tasks(db_path: str | Path = DEFAULT_DB_PATH) -> list[dict]:
    with _connection(db_path) as conn:
        rows = conn.execute(
            """SELECT t.*, u.username
               FROM diagnosis_tasks AS t
               INNER JOIN users AS u ON u.user_id = t.user_id
               WHERE t.status = ?
               ORDER BY t.created_at DESC, t.task_id DESC""",
            ("failed",),
        )
        return [dict(row) for row in rows]


def count_task_tool_calls(db_path: str | Path = DEFAULT_DB_PATH) -> list[dict]:
    """无匹配调用时 c.id 为 NULL，COUNT(c.id) 会忽略它。"""
    with _connection(db_path) as conn:
        rows = conn.execute(
            """SELECT t.task_id, COUNT(c.id) AS tool_call_count
               FROM diagnosis_tasks AS t
               LEFT JOIN tool_calls AS c ON c.task_id = t.task_id
               GROUP BY t.task_id
               ORDER BY t.task_id"""
        )
        return [dict(row) for row in rows]
