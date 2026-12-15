"""通过 Windows 兼容的 spawn 进程测试真实 Redis 的全局限流。"""

import multiprocessing as mp
import os
from importlib import import_module
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def demo():
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
        yield import_module("03_redis.multi_worker_demo")


@pytest.fixture(scope="module")
def completed_round(demo):
    return demo.run_experiment()


def test_four_independent_workers_and_connections(completed_round):
    workers = completed_round["workers"]
    assert len(workers) == 4
    assert {row["worker"] for row in workers} == {0, 1, 2, 3}
    assert len({row["pid"] for row in workers}) == 4
    assert all(row["pid"] != os.getpid() and row["exitcode"] == 0 for row in workers)
    assert len({row["client_id"] for row in workers}) == 4
    assert all(row["client_id"] is not None and len(row["decisions"]) == 25 for row in workers)
    assert completed_round["remaining_worker_connections"] == completed_round["remaining_keys"] == 0


def test_workers_share_one_global_quota(completed_round):
    decisions = [decision for row in completed_round["workers"] for decision in row["decisions"]]
    assert sorted(count for count, _, _ in decisions) == list(range(1, 101))
    assert all(allowed == (count <= 20) and 0 < ttl <= 60 for count, allowed, ttl in decisions)
    assert (completed_round["requests"], completed_round["allowed"], completed_round["rejected"]) == (100, 20, 80)
    assert completed_round["redis_count"] == 100
    assert 0 < completed_round["ttl"] <= 60


def test_other_user_gets_its_own_window(completed_round):
    other = completed_round["other"]
    assert [item.count for item in other] == list(range(1, 22))
    assert [item.allowed for item in other] == [True] * 20 + [False]
    assert all(0 < item.ttl <= 60 for item in other)
    assert completed_round["first_user_unchanged"]


def test_worker_failure_leaves_no_process_connection_or_key(demo):
    with pytest.raises(demo.WorkerRoundError) as caught:
        demo.run_experiment(failing_worker=0)
    report = caught.value.report
    workers = report["workers"]
    failed = workers[0]
    assert failed["exitcode"] == 1 and "注入 Worker 异常" in failed["error"]
    assert failed["client_id"] is not None and len(failed["decisions"]) == 1
    assert all(row["exitcode"] == 0 for row in workers[1:])
    assert report["requests"] == report["redis_count"] == 76
    assert {row["pid"] for row in workers}.isdisjoint(child.pid for child in mp.active_children())
    assert report["remaining_worker_connections"] == report["remaining_keys"] == 0
