"""在独立 PostgreSQL Schema 中验证 Repository 和 Service。"""

from functools import partial
from importlib import import_module
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def lab(monkeypatch, postgres_password):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    demo = import_module("03_sqlalchemy.repository_demo")

    def run(experiment):
        result, resources, _ = demo.run(postgres_password, experiment)
        assert resources == (0, 0, 0)
        return result

    return demo, run


def test_queries_and_repository_does_not_commit_or_close(lab):
    demo, run = lab
    ids, detail, missing, local, final = run(demo.access)
    assert ids == ("U001", "T001", "A001", "C001")
    assert detail == {"task_id": "T001", "status": "running", "remaining_budget": 5}
    assert missing is None
    assert local == ("reserved", True)
    assert final == (5, [("read", "reserved")])


def test_reserve_commits_then_save_uses_separate_transaction(lab):
    demo, run = lab
    reserved, committed, saved_id, missing, saved, final = run(demo.success)
    assert reserved == {"record_id": saved_id, "remaining_budget": 4}
    assert isinstance(saved_id, str) and saved_id
    assert committed == ("executing", 4, [("new", "reserved"), ("read", "reserved")])
    assert missing is None
    assert saved == (saved_id, "success", {"operation": "read"}, {"value": 7})
    assert final == ("executing", 4, [("new", "success"), ("read", "reserved")])


def test_approval_unavailable_preserves_state(lab):
    demo, run = lab
    failure, constraint, before, after = run(partial(demo.rejection, scenario="approval"))
    assert (failure, constraint) == (demo.ApprovalUnavailable, None)
    assert before == after == ("approved", 5, [("read", "reserved")])


def test_no_budget_rolls_back_approval(lab):
    demo, run = lab
    failure, constraint, before, after = run(partial(demo.rejection, scenario="budget"))
    assert (failure, constraint) == (demo.NoBudget, None)
    assert before == after == ("approved", 0, [("read", "reserved")])


def test_duplicate_rolls_back_budget_and_approval(lab):
    demo, run = lab
    failure, constraint, before, after = run(partial(demo.rejection, scenario="duplicate"))
    assert (failure, constraint) == (demo.DuplicateToolCall, ("23505", "uq_tool_calls_task_call"))
    assert before == after == ("approved", 5, [("read", "reserved")])


def test_other_unique_constraint_propagates_integrity_error(lab):
    demo, run = lab

    class CollidingPrimaryKey(demo.ToolCallRepository):
        async def create_reserved(self, session, task_id, tool_call_id, tool_args):
            session.add(demo.base.ToolCall(
                id="C001", task_id=task_id, tool_call_id=tool_call_id, tool_args=tool_args
            ))
            return "C001"

    async def experiment(factory, engine):
        service = demo.ToolExecutionService(factory, calls=CollidingPrimaryKey())
        with pytest.raises(IntegrityError) as caught:
            await service.reserve("T001", "A001", "distinct", {})
        orig = caught.value.orig
        return orig.sqlstate, orig.diag.constraint_name, await demo.state(factory)

    assert run(experiment) == ("23505", "pk_tool_calls", ("approved", 5, [("read", "reserved")]))


def test_shared_service_has_one_session_per_transaction(lab):
    demo, run = lab
    results, approvals, (budget, calls), sessions, pids, same_session, steps = run(demo.concurrent)
    assert (sessions, pids, same_session) == (4, 4, True)
    winners = {i for i, result in enumerate(results) if result is not None}
    assert len(winners) == 2
    assert {results[i]["remaining_budget"] for i in winners} == {0, 1}
    assert budget == 0
    assert set(calls) == {("read", "reserved")} | {(f"call-{i}", "reserved") for i in winners}
    assert approvals == ["executing" if i in winners else "approved" for i in range(4)]
    assert steps == [3 if i in winners else 2 for i in range(4)]
