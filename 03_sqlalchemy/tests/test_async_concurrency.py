"""真实 PostgreSQL 并发及恢复测试，最后一个模拟工具测试独立离线运行。"""

import asyncio
from collections import Counter
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    return import_module("03_sqlalchemy.async_concurrency_demo")


@pytest.fixture
def run(demo, postgres_password):
    def execute(experiment):
        result, resources, _ = demo.run(postgres_password, experiment)
        assert resources == (0, 0, 0)
        return result
    return execute


def test_session_isolation_and_permits(demo, run):
    sessions, peak, values, borrowed, permits = run(demo.isolation)
    assert (sessions, peak, values) == (10, 3, [5] * 10)
    assert (borrowed, permits) == (0, 3)


def test_atomic_budget(demo, run):
    outcomes, (budget, calls) = run(demo.budget)
    assert Counter(outcomes) == {2: 1, 1: 1, 0: 1, "insufficient_budget": 7}
    assert budget == 0
    winners = {f"call-{i}" for i, result in enumerate(outcomes) if type(result) is int}
    assert len(calls) == len(winners) == 3
    assert set(calls) == {(key, "reserved") for key in winners}


def test_unique_conflict_rolls_back(demo, run):
    outcomes, state = run(demo.duplicates)
    assert Counter(outcomes) == {9: 1, ("23505", "uq_tool_calls_task_call"): 9}
    assert state == (9, [("same", "reserved")])


def test_approval_matches_task_and_has_one_winner(demo, run):
    mismatch, outcomes, status = run(demo.approvals)
    assert mismatch is None
    assert Counter(outcomes) == {None: 3, "A001": 1}
    assert status == "executing"


def test_joint_commit_and_rollback(demo, run):
    data = run(demo.joint)
    existing = (4, [("existing", "reserved")])
    assert data["empty"] == ("A001", None, "insufficient_budget", (0, []), (0, []), "approved")
    assert data["duplicate"] == (
        "A001", 3, ("23505", "uq_tool_calls_task_call"), existing, existing, "approved"
    )
    assert data["success"] == (
        "A001", 4, "committed", (5, []), (4, [("new", "reserved")]), "executing"
    )


# 独立探测顺序：借出数、SELECT 1、同一实验的锁等待数、重新锁定的真实预算。
RECOVERED = (0, 1, 0, 5)


def test_statement_timeout(demo, run):
    assert run(demo.statement_timeout) == (4, "57014", RECOVERED)


def test_lock_timeout(demo, run):
    assert run(demo.lock_timeout) == (
        "A001", "55P03", RECOVERED, "approved", (4, [("read", "reserved")])
    )


def test_explicit_cancel_propagates_and_releases(demo, run):
    inside, worker, caller, cancelled, permits, probe = run(demo.user_cancel)
    assert worker is caller is asyncio.CancelledError
    assert cancelled and inside == 4 and permits == 1
    assert probe == RECOVERED


def test_client_deadline_cancels_query(demo, run):
    inside, during_query, outer, probe = run(demo.client_timeout)
    assert inside == 4 and during_query
    assert outer is TimeoutError
    assert probe == RECOVERED


def test_recovery_by_original_business_key(demo, run):
    result = run(demo.commit_recovery)
    assert result["before"] == (4, ("UNKNOWN", False), (5, []))
    committed = (4, [("post", "reserved")])
    assert result["after"] == (4, ("CONFIRMED", False), committed)
    assert result["mismatch"] == ("MISMATCH", False)
    assert result["repeat"] == ("CONFIRMED", False)
    assert result["final"] == committed


def test_no_replay_or_refund_on_tool_failure(demo, run):
    unknown, lost, failed, saved, payload, history = run(demo.tool_recovery)
    assert unknown == ("UNKNOWN", True)
    assert lost == (4, [("lost", "reserved")])
    assert failed == (3, [("lost", "reserved"), ("save", "reserved")])
    assert saved == (3, [("lost", "reserved"), ("save", "success")])
    assert payload == {"applied": True}
    assert history == ["lost", "save"]


def test_offline_unknown_write_has_one_effect(demo):
    history = []
    assert demo.unknown_write(history, "request") == ("UNKNOWN", True)
    assert history == ["request"]
