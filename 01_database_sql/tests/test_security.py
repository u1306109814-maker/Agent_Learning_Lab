"""仅使用临时数据库，分别核对用户可见结果和数据库实际记录。"""

import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crud
import security_demo as security
from database import get_connection, init_db


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "security.db"
    init_db(path)
    crud.create_user("u1", "张三", path)
    crud.create_user("u2", "李四", path)
    # 两个用户都拥有 running 任务，时间相同以验证稳定排序。
    with closing(get_connection(path)) as conn, conn:
        conn.executemany(
            """INSERT INTO diagnosis_tasks (task_id, user_id, device_id, status, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            [
                ("t1", "u1", "dev1", "running", "2026-01-01 00:00:00"),
                ("t2", "u1", "dev2", "pending", "2026-01-01 00:00:00"),
                ("t3", "u1", "dev3", "running", "2026-01-01 00:00:00"),
                ("t4", "u2", "dev4", "running", "2026-01-01 00:00:00"),
            ],
        )
    token = security.current_user.set("u1")
    try:
        yield path
    finally:
        security.current_user.reset(token)


def snapshot(path: Path) -> list[tuple]:
    """绕开被测接口，在新连接中比较两位用户的全部任务字段。"""
    with closing(get_connection(path)) as conn:
        return conn.execute("SELECT * FROM diagnosis_tasks ORDER BY task_id").fetchall()


def test_read_own_and_hide_other_tasks(db: Path) -> None:
    assert security.get_owned_task("t1", db) == crud.get_task("t1", db)
    assert security.get_owned_task("t4", db) is None
    assert security.get_owned_task("missing", db) is None
    token = security.current_user.set("u2")
    try:
        assert security.get_owned_task("t4", db)["user_id"] == "u2"
        assert security.get_owned_task("t1", db) is None
        assert [row["task_id"] for row in security.list_owned_tasks(db)] == ["t4"]
    finally:
        security.current_user.reset(token)


def test_update_only_owned_task(db: Path) -> None:
    before = snapshot(db)
    assert security.update_owned_task_status("t1", "completed", db) is True
    after = snapshot(db)
    assert crud.get_task("t1", db)["status"] == "completed"
    assert after[1:] == before[1:]
    for task_id in ("t4", "missing"):
        assert security.update_owned_task_status(task_id, "failed", db) is False
    assert snapshot(db) == after


def test_list_isolation_filter_sort_and_limit(db: Path) -> None:
    assert [r["task_id"] for r in security.list_owned_tasks(db)] == ["t3", "t2", "t1"]
    rows = security.list_owned_tasks(db, status="running", direction="ASC", limit=100)
    assert [r["task_id"] for r in rows] == ["t1", "t3"]
    rows = security.list_owned_tasks(db, sort_by="status", direction="ASC", limit=2)
    assert [r["task_id"] for r in rows] == ["t2", "t1"]
    assert security.list_owned_tasks(db, sort_by="task_id", limit=1)[0]["task_id"] == "t3"
    assert security.list_owned_tasks(db, limit=0) == []


def test_special_characters_are_literal_values(db: Path) -> None:
    special = "O'Brien;--"
    crud.create_task(special, "u1", "device", db)
    assert security.get_owned_task(special, db)["task_id"] == special
    assert security.update_owned_task_status(special, "running", db) is True
    assert crud.get_task(special, db)["status"] == "running"
    before = snapshot(db)
    untrusted = "t1' OR '1'='1"
    assert security.get_owned_task(untrusted, db) is None
    assert security.update_owned_task_status(untrusted, "failed", db) is False
    with pytest.raises(ValueError, match="状态"):
        security.update_owned_task_status("t1", "running' --", db)
    assert snapshot(db) == before


@pytest.mark.parametrize("options", [
    {"sort_by": "user_id"}, {"sort_by": "created_at, task_id"},
    {"direction": "desc"}, {"direction": "ASC NULLS LAST"},
    {"status": "unknown"}, {"status": "running' --"},
    {"limit": -1}, {"limit": 101}, {"limit": 1.5}, {"limit": "10"}, {"limit": True},
])
def test_reject_invalid_options(db: Path, options: dict) -> None:
    before = snapshot(db)
    with pytest.raises(ValueError):
        security.list_owned_tasks(db, **options)
    assert snapshot(db) == before


def test_missing_identity_denies_all_access(db: Path) -> None:
    before = snapshot(db)
    token = security.current_user.set(None)
    try:
        with pytest.raises(PermissionError):
            security.get_owned_task("t1", db)
        with pytest.raises(PermissionError):
            security.update_owned_task_status("t1", "failed", db)
        with pytest.raises(PermissionError):
            security.list_owned_tasks(db)
    finally:
        security.current_user.reset(token)
    assert snapshot(db) == before
