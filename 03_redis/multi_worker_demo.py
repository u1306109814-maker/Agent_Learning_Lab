"""用四个 spawn 进程验证同一用户的 Redis 固定窗口额度。"""

import asyncio
import multiprocessing as mp
import os
from time import monotonic
from uuid import uuid4

from redis.asyncio import Redis

if __package__:
    from .atomic_demo import REQUEST_LIMIT, check_limit
    from .connection_demo import REDIS_URL
else:
    from atomic_demo import REQUEST_LIMIT, check_limit
    from connection_demo import REDIS_URL

WORKERS = 4
REQUESTS_PER_WORKER = 25
KEY_PREFIX = "agent_lab:multi_worker:"
CLIENT_OPTIONS = {"decode_responses": True, "socket_connect_timeout": 3, "socket_timeout": 3}


class WorkerRoundError(RuntimeError):
    """子进程失败，报告包含已收集的结果和清理状态。"""

    def __init__(self, report):
        super().__init__("至少一个限流 Worker 失败")
        self.report = report


async def run_worker(index, barrier, key, client_name, inject_failure):
    report = {"worker": index, "pid": os.getpid(), "client_id": None, "decisions": [], "error": None}
    client = Redis.from_url(REDIS_URL, client_name=client_name, max_connections=1, **CLIENT_OPTIONS)
    try:
        report["client_id"] = await client.client_id()
        # 子进程的唯一协程在所有连接就绪前停在这里。
        barrier.wait(timeout=12)
        for sequence in range(REQUESTS_PER_WORKER):
            decision = await check_limit(client, key)
            report["decisions"].append((decision.count, decision.allowed, decision.ttl))
            if inject_failure and sequence == 0:
                raise RuntimeError("注入 Worker 异常")
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        await client.aclose()
    return report


def worker_entry(index, barrier, key, client_name, sender, inject_failure):
    """顶层入口可被 Windows spawn 导入。只通过管道回传本地观测。"""
    with sender:
        report = asyncio.run(run_worker(index, barrier, key, client_name, inject_failure))
        sender.send(report)
    if report["error"] is not None:
        raise SystemExit(1)


def stop_processes(processes):
    """异常兜底。先给终止机会，再杀死仍存活的进程并回收句柄。"""
    for process in processes:
        if process.is_alive():
            process.terminate()
    deadline = monotonic() + 3
    for process in processes:
        process.join(max(0, deadline - monotonic()))
    for process in processes:
        if process.is_alive():
            process.kill()
    deadline = monotonic() + 3
    for process in processes:
        process.join(max(0, deadline - monotonic()))
    remaining = [process.pid for process in processes if process.is_alive()]
    for process in processes:
        if not process.is_alive():
            process.close()
    if remaining:
        raise RuntimeError(f"无法回收本轮 Worker：{remaining}")


def run_workers(key, client_name, failing_worker=None, *, target=worker_entry, worker_args=()):
    """复用 spawn、屏障、进程退出及超时管理，业务逻辑由入口决定。"""
    context = mp.get_context("spawn")
    barrier = context.Barrier(WORKERS)
    processes, readers = [], []
    deadline = monotonic() + 25
    try:
        for index in range(WORKERS):
            reader, sender = context.Pipe(duplex=False)
            readers.append(reader)
            with sender:
                process = context.Process(
                    target=target,
                    args=(index, barrier, key, client_name, sender, index == failing_worker, *worker_args),
                )
                process.start()
            processes.append(process)

        reports = []
        for reader in readers:
            if not reader.poll(max(0, deadline - monotonic())):
                raise TimeoutError("等待 Worker 结果超时")
            reports.append(reader.recv())
        for process, report in zip(processes, reports, strict=True):
            process.join(max(0, deadline - monotonic()))
            if process.is_alive():
                raise TimeoutError(f"等待 Worker {process.pid} 退出超时")
            report["exitcode"] = process.exitcode
        return reports
    finally:
        for reader in readers:
            reader.close()
        stop_processes(processes)


async def finish_round(user001, user002, client_name, probe_other_user):
    """Worker 退出后，从独立连接读取状态并清理本轮的两个键。"""
    async with Redis.from_url(REDIS_URL, **CLIENT_OPTIONS) as client:
        try:
            async with asyncio.timeout(3):
                while any(info["name"] == client_name for info in await client.client_list()):
                    await asyncio.sleep(0.025)

            count = await client.get(user001)
            ttl = await client.ttl(user001)
            other = []
            if probe_other_user:
                # 原用户额度用尽后，另一个用户仍可获得完整的 20 次额度。
                other = [await check_limit(client, user002) for _ in range(REQUEST_LIMIT + 1)]
            unchanged = await client.get(user001) == count
        finally:
            await client.delete(user001, user002)
            remaining_keys = await client.exists(user001, user002)
            if remaining_keys:
                raise AssertionError("本轮限流键仍存在")
    return {
        "redis_count": None if count is None else int(count), "ttl": ttl, "other": other,
        "first_user_unchanged": unchanged, "remaining_keys": remaining_keys,
        "remaining_worker_connections": 0,
    }


def run_experiment(*, failing_worker=None):
    run_id = uuid4().hex
    user001 = f"{KEY_PREFIX}{run_id}:user001"
    user002 = f"{KEY_PREFIX}{run_id}:user002"
    client_name = f"agent_lab_worker_{run_id}"
    reports = None
    passed = False
    try:
        reports = run_workers(user001, client_name, failing_worker)
        passed = all(row["exitcode"] == 0 and row["error"] is None for row in reports)
    finally:
        state = asyncio.run(finish_round(user001, user002, client_name, probe_other_user=passed))
    decisions = [decision for row in reports for decision in row["decisions"]]
    allowed = sum(decision[1] for decision in decisions)
    state.update(workers=reports, requests=len(decisions), allowed=allowed, rejected=len(decisions) - allowed)
    if not passed:
        raise WorkerRoundError(state)
    return state


def main():
    result = run_experiment()
    workers = result["workers"]
    assert len({w["pid"] for w in workers}) == len({w["client_id"] for w in workers}) == WORKERS
    assert all(len(row["decisions"]) == REQUESTS_PER_WORKER for row in workers)
    counts = sorted(count for row in workers for count, _, _ in row["decisions"])
    assert counts == list(range(1, 101))
    assert (result["requests"], result["allowed"], result["rejected"], result["redis_count"]) == (100, 20, 80, 100)
    assert 0 < result["ttl"] <= 60
    assert [item.allowed for item in result["other"]] == [True] * 20 + [False]
    assert result["first_user_unchanged"]
    for row in workers:
        print("Worker", row["worker"], "PID", row["pid"], "CLIENT ID", row["client_id"],
              "请求", len(row["decisions"]), "允许", sum(item[1] for item in row["decisions"]),
              "退出码", row["exitcode"])
    print("user001", "请求", result["requests"], "允许", result["allowed"], "拒绝", result["rejected"],
          "最终计数", result["redis_count"], "TTL", result["ttl"])
    print("user002", "允许", sum(item.allowed for item in result["other"]),
          "最后一次", result["other"][-1], "user001 计数未变", result["first_user_unchanged"])
    print("残留 Worker 连接", result["remaining_worker_connections"], "残留键", result["remaining_keys"])


if __name__ == "__main__":
    mp.freeze_support()
    main()
