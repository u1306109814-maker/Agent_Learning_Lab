"""每组并发请求共享同一个临时文件，结束后重新连接核对持久化结果。"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import concurrency_demo as demo
import transaction_demo
from database import get_connection


@pytest.mark.parametrize("processes", [False, True], ids=["threads", "processes"])
@pytest.mark.parametrize("case", ["budget", "duplicate"])
def test_budget_race(tmp_path: Path, processes: bool, case: str) -> None:
    path = tmp_path / "race.db"
    demo.setup_demo(path)
    outcomes = demo.run_race(path, case, processes)
    if case == "budget":
        assert outcomes == {"reserved": 3, "insufficient_budget": 7}
        assert demo.snapshot(path) == (0, "approved", 3, 3)
    else:
        assert outcomes == {"reserved": 1, "SQLITE_CONSTRAINT_UNIQUE": 9}
        assert demo.snapshot(path) == (2, "approved", 1, 1)


def test_only_one_process_claims_approval(tmp_path: Path) -> None:
    path = tmp_path / "claim.db"
    demo.setup_demo(path)
    assert demo.run_race(path, "approval", processes=True) == {"claimed": 1, "not_claimed": 3}
    assert demo.snapshot(path) == (3, "executing", 0, 0)


def test_joint_commit_and_repeated_claim(tmp_path: Path) -> None:
    path = tmp_path / "joint.db"
    demo.setup_demo(path)
    assert demo.claim_and_reserve("a1", "t1", "r1", "call1", "read", path) == "reserved"
    assert demo.snapshot(path) == (2, "executing", 1, 1)
    assert demo.claim_and_reserve("a1", "t1", "r2", "call2", "read", path) == "not_claimed"
    assert demo.snapshot(path) == (2, "executing", 1, 1)


def test_joint_rollback_without_budget(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    demo.setup_demo(path, budget=0)
    result = demo.claim_and_reserve("a1", "t1", "r1", "call1", "read", path)
    assert result == "insufficient_budget"
    assert demo.snapshot(path) == (0, "approved", 0, 0)


def test_joint_insert_failure_restores_approval_and_budget(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.db"
    demo.setup_demo(path)
    assert demo.reserve_tool_call("t1", "r1", "call1", "read", path) == "reserved"
    with pytest.raises(sqlite3.IntegrityError) as error:
        demo.claim_and_reserve("a1", "t1", "r2", "call1", "read", path)
    assert error.value.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE"
    assert demo.snapshot(path) == (2, "approved", 1, 1)
    # 失败没有占用审批资格，换一个调用编号可正常重试。
    assert demo.claim_and_reserve("a1", "t1", "r2", "call2", "read", path) == "reserved"
    assert demo.snapshot(path) == (1, "executing", 2, 2)


def test_write_lock_is_not_budget_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "locked.db"
    demo.setup_demo(path)
    with closing(get_connection(path)) as holder, holder:
        holder.execute("BEGIN IMMEDIATE")
        # 只缩短本次测试的竞争连接等待时间，持锁连接一直保留到断言结束。
        contender = get_connection(path)
        contender.execute("PRAGMA busy_timeout = 50")
        monkeypatch.setattr(transaction_demo, "get_connection", lambda db_path: contender)
        with pytest.raises(sqlite3.OperationalError) as error:
            demo.reserve_tool_call("t1", "r1", "call1", "read", path)
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert demo.snapshot(path) == (3, "approved", 0, 0)
