"""使用真实 Redis 和 PostgreSQL 验证跨进程限流及联合事务。"""

import multiprocessing as mp
import os
from collections import Counter
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def lab():
    if os.getenv("AGENT_LAB_PG_TEST") != "1":
        pytest.skip("设置 AGENT_LAB_PG_TEST=1 启用真实 PostgreSQL 集成测试")
    password = os.getenv("PGPASSWORD")
    if not password:
        pytest.fail("已启用集成测试，缺少 PGPASSWORD", pytrace=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
        yield import_module("03_redis.integrated_limit_budget_demo"), password


@pytest.fixture(scope="module")
def completed_round(lab):
    demo, password = lab
    return demo.run_experiment(password)


def test_rate_limited_requests_do_not_use_postgresql(completed_round):
    workers = completed_round["workers"]
    assert len({worker["pid"] for worker in workers}) == len({worker["client_id"] for worker in workers}) == 4
    assert all(worker["client_id"] is not None and worker["exitcode"] == 0 for worker in workers)
    assert all(len(worker["requests"]) == 25 for worker in workers)
    requests = completed_round["requests"]
    assert sorted(row["count"] for row in requests) == list(range(1, 101))
    assert len({row["approval_id"] for row in requests}) == len({row["call_id"] for row in requests}) == 100
    rejected = [row for row in requests if row["outcome"] == "rate_limited"]
    assert len(rejected) == 80
    assert all(row["count"] > 20 and row["sql"] == row["checkouts"] == 0 for row in rejected)
    assert all(row["sql"] > 0 and row["checkouts"] > 0 for row in requests if row["count"] <= 20)


def test_atomic_budget_has_seven_commits_and_no_negative_values(completed_round):
    assert completed_round["outcomes"] == {"rate_limited": 80, "reserved": 7, "no_budget": 13}
    reserved = [row for row in completed_round["requests"] if row["outcome"] == "reserved"]
    assert sorted(row["remaining"] for row in reserved) == list(range(7))
    assert completed_round["database"]["remaining"] == 0
    assert completed_round["redis"]["count"] == 100
    assert 0 < completed_round["redis"]["ttl"] <= 60


def test_insufficient_budget_rolls_back_approval_and_creates_no_tool_record(completed_round):
    denied = [row for row in completed_round["requests"] if row["outcome"] == "no_budget"]
    assert len(denied) == 13
    database = completed_round["database"]
    assert {row["approval_id"] for row in denied} == {
        approval for approval, status in database["approvals"].items() if status == "approved"
    }
    assert all(row["call_id"] not in database["tools"] and row["record_id"] is None for row in denied)


def test_committed_approvals_and_tool_rows_match_successful_requests(completed_round):
    reserved = [row for row in completed_round["requests"] if row["outcome"] == "reserved"]
    database = completed_round["database"]
    assert Counter(database["approvals"].values()) == {"executing": 7, "approved": 13}
    assert {row["approval_id"] for row in reserved} == {
        approval for approval, status in database["approvals"].items() if status == "executing"
    }
    assert database["tools"] == {row["call_id"]: (row["record_id"], "reserved") for row in reserved}
    assert all(worker["pg_pool"] == (0, 0, 0) for worker in completed_round["workers"])
    assert completed_round["pg_connections"] == completed_round["redis"]["connections"] == 0
    assert completed_round["redis"]["keys"] == 0 and completed_round["schema_removed"]


def test_injected_failure_after_insert_rolls_back_and_releases_resources(lab):
    demo, password = lab
    with pytest.raises(demo.WorkerRoundError) as caught:
        demo.run_experiment(password, inject_failure=True)
    report = caught.value.report
    workers = report["workers"]
    assert len(workers) == 4 and all(worker["exitcode"] == 1 for worker in workers)
    assert all(worker["pg_pool"] == (0, 0, 0) and "已 flush" in worker["error"] for worker in workers)
    assert {worker["pid"] for worker in workers}.isdisjoint(child.pid for child in mp.active_children())
    assert report["outcomes"] == {"injected_failure": 4}
    assert all(row["sql"] >= 3 for row in report["requests"])
    assert report["redis"]["count"] == 4
    assert report["database"]["remaining"] == 7
    assert Counter(report["database"]["approvals"].values()) == {"approved": 20}
    assert report["database"]["tools"] == {}
    assert report["pg_connections"] == report["redis"]["connections"] == report["redis"]["keys"] == 0
    assert report["schema_removed"]
