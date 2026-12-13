"""在同一事务中预留一单位预算并登记工具调用。"""

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from database import get_connection, init_db


def reserve_tool_call(
    task_id: str, record_id: str, tool_call_id: str, tool_name: str, db_path: str | Path
) -> str:
    """返回预留结果或业务拒绝原因。数据库异常在回滚后向调用方传播。"""
    with closing(get_connection(db_path)) as conn, conn:
        conn.execute("BEGIN")
        result = reserve_in_transaction(conn, task_id, record_id, tool_call_id, tool_name)
        if result != "reserved":
            conn.rollback()
    return result


def reserve_in_transaction(
    conn: sqlite3.Connection, task_id: str, record_id: str, tool_call_id: str, tool_name: str
) -> str:
    """复用调用方的事务，提交、回滚和关闭连接均由调用方负责。"""
    updated = conn.execute(
        """UPDATE diagnosis_tasks
           SET remaining_budget = remaining_budget - ?
           WHERE task_id = ? AND status = ? AND remaining_budget > ?""",
        (1, task_id, "running", 0),
    )
    if updated.rowcount == 0:
        # 只在条件更新失败后查询原因，不用预读的余额决定是否扣减。
        task = conn.execute(
            "SELECT status FROM diagnosis_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if task is None:
            return "task_not_found"
        if task[0] != "running":
            return "task_not_running"
        return "insufficient_budget"

    conn.execute(
        """INSERT INTO tool_calls (id, task_id, tool_call_id, tool_name, status)
           VALUES (?, ?, ?, ?, ?)""",
        (record_id, task_id, tool_call_id, tool_name, "reserved"),
    )
    return "reserved"


def show_state(db_path: Path, label: str) -> None:
    """重新连接，展示其他连接能看到的已提交数据。"""
    with closing(get_connection(db_path)) as conn:
        budget, count = conn.execute(
            """SELECT t.remaining_budget, COUNT(c.id)
               FROM diagnosis_tasks AS t LEFT JOIN tool_calls AS c ON c.task_id = t.task_id
               WHERE t.task_id = ? GROUP BY t.task_id""",
            ("t1",),
        ).fetchone()
    print(f"{label}：剩余预算 {budget}，工具记录 {count} 条")


def main() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "demo.db"
        init_db(path)
        with closing(get_connection(path)) as conn, conn:
            conn.execute("INSERT INTO users (user_id, username) VALUES (?, ?)", ("u1", "测试用户"))
            conn.execute(
                """INSERT INTO diagnosis_tasks (task_id, user_id, device_id, status)
                   VALUES (?, ?, ?, ?)""",
                ("t1", "u1", "dev1", "running"),
            )

        print("实验一：预留预算并提交")
        show_state(path, "提交前")
        result = reserve_tool_call("t1", "r1", "call1", "read", path)
        print(f"预留结果：{result}")
        show_state(path, "提交后")

        print("\n实验二：使用新主键重复登记同一任务的 call1")
        show_state(path, "事务前")
        try:
            reserve_tool_call("t1", "r2", "call1", "read", path)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            print(f"INSERT 失败：{error}")
        else:
            raise AssertionError("预期的联合唯一约束没有触发")
        show_state(path, "回滚后")


if __name__ == "__main__":
    main()
