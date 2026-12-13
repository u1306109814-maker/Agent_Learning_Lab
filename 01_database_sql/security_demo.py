"""用户隔离实验。仅由可信调用端设置身份，不从查询参数或模型输出读取身份。"""

from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory

import crud
from database import init_db

# 模拟认证上下文。实际应用应由认证层验证身份后设置，并在请求结束时恢复。
current_user: ContextVar[str | None] = ContextVar("current_user", default=None)
STATUSES = ("pending", "running", "completed", "failed", "cancelled", "pending_approval")
SORT_COLUMNS = {"created_at": "created_at", "task_id": "task_id", "status": "status"}
DIRECTIONS = {"ASC": "ASC", "DESC": "DESC"}


def _user_id() -> str:
    user_id = current_user.get()
    if not user_id:
        raise PermissionError("缺少可信用户身份")
    return user_id


def get_owned_task(task_id: str, db_path: str | Path) -> dict | None:
    """任务不存在或不属于当前用户时均返回 None。"""
    user_id = _user_id()
    with crud._connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM diagnosis_tasks WHERE task_id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        return dict(row) if row is not None else None


def update_owned_task_status(task_id: str, status: str, db_path: str | Path) -> bool:
    """同一条 UPDATE 完成归属检查与更新，提交后返回是否匹配。"""
    user_id = _user_id()
    if status not in STATUSES:
        raise ValueError("非法任务状态")
    with crud._connection(db_path) as conn:
        updated = conn.execute(
            "UPDATE diagnosis_tasks SET status = ? WHERE task_id = ? AND user_id = ?",
            (status, task_id, user_id),
        ).rowcount
    return updated == 1


def list_owned_tasks(
    db_path: str | Path, *, status: str | None = None, sort_by: str = "created_at",
    direction: str = "DESC", limit: int = 10,
) -> list[dict]:
    """只列出当前用户的任务。排序片段来自固定映射，其余值全部绑定。"""
    user_id = _user_id()
    if type(limit) is not int or not 0 <= limit <= 100:
        raise ValueError("limit 必须是 0 到 100 之间的整数")
    if status is not None and status not in STATUSES:
        raise ValueError("非法任务状态")
    if not isinstance(sort_by, str) or sort_by not in SORT_COLUMNS:
        raise ValueError("非法排序字段")
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        raise ValueError("非法排序方向")
    if status is None and sort_by == "created_at" and direction == "DESC":
        return crud.list_user_tasks(user_id, limit, db_path)

    column = SORT_COLUMNS[sort_by]
    order = DIRECTIONS[direction]
    ordering = f"{column} {order}"
    if column != "task_id":
        ordering += f", task_id {order}"

    sql = "SELECT * FROM diagnosis_tasks WHERE user_id = ?"
    params = [user_id]
    if status is not None:
        sql += " AND status = ?"
        params.append(status)
    sql += f" ORDER BY {ordering} LIMIT ?"
    with crud._connection(db_path) as conn:
        return [dict(row) for row in conn.execute(sql, (*params, limit))]


def main() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "security.db"
        init_db(path)
        crud.create_user("u1", "张三", path)
        crud.create_user("u2", "李四", path)
        crud.create_task("t1", "u1", "dev1", path)
        crud.create_task("t2", "u2", "dev2", path)
        special_id = "O'Brien;--"
        crud.create_task(special_id, "u1", "dev3", path)

        token = current_user.set("u1")
        try:
            print("当前用户 u1，查询自己的任务：", get_owned_task("t1", path)["task_id"])
            print("查询他人任务：", get_owned_task("t2", path))
            print("查询不存在的任务：", get_owned_task("missing", path))
            print("修改他人任务是否成功：", update_owned_task_status("t2", "failed", path))
            print("特殊字符按原值匹配：", get_owned_task(special_id, path)["task_id"])
            print("当前用户任务列表：", [row["task_id"] for row in list_owned_tasks(path)])
            for options in ({"sort_by": "created_at, user_id"}, {"direction": "DESC NULLS LAST"}):
                try:
                    list_owned_tasks(path, **options)
                except ValueError as error:
                    print("拒绝排序参数：", error)
        finally:
            current_user.reset(token)
        # 演示端独立核对数据库，不向当前用户接口返回其他用户的任务详情。
        print("演示端复核：他人任务状态保持 pending =", crud.get_task("t2", path)["status"] == "pending")


if __name__ == "__main__":
    main()
