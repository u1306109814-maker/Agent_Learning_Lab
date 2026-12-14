"""验收真实 PostgreSQL 冲突及数据库离线可运行的重试策略。"""

from contextlib import contextmanager

import pytest
from psycopg import errors


@pytest.fixture
def retry_demo(demo_path):
    """加载演示模块，纯策略测试无需数据库凭据。"""
    import transaction_retry_demo

    return transaction_retry_demo


@pytest.mark.parametrize(("reverse", "retry", "attempts", "commits", "codes", "final"), [
    (True, False, [1, 1], 1, ["40P01"], {"T001": 4, "T002": 7}),
    (False, False, [1, 1], 2, [], {"T001": 3, "T002": 6}),
    (True, True, [1, 2], 2, ["40P01"], {"T001": 3, "T002": 6}),
])
def test_budget_transactions(retry_demo, postgres_password, reverse, retry, attempts, commits, codes, final):
    """检验真死锁、同序提交、重试次数及无重复扣减。"""
    result = retry_demo.run_budget_pair(postgres_password, reverse_order=reverse, retry=retry)
    workers = result["workers"]
    assert sorted(worker["attempts"] for worker in workers) == attempts
    assert sum(worker["committed"] for worker in workers) == commits
    assert [code for worker in workers for code in worker["sqlstates"]] == codes
    assert result["budgets"] == final


def test_lock_timeout(retry_demo, postgres_password):
    """55P03 只尝试一次，B 先前的更新回滚，释放锁后独立事务可更新。"""
    result = retry_demo.run_lock_timeout(postgres_password)
    assert result["sqlstate"] == "55P03"
    assert result["attempts"] == (1,)
    assert result["after_rollback"] == {"T001": 5, "T002": 8}
    assert result["budgets"] == {"T001": 4, "T002": 8}


def test_serializable_retry(retry_demo, postgres_password):
    """真实 40001 后重新看到上限，并确认失败事务的任务未入库。"""
    result = retry_demo.run_serializable_retry(postgres_password)
    winner, rejected = sorted(result["workers"], key=lambda worker: len(worker["counts"]))
    assert winner["counts"] == (2,)
    assert winner["sqlstates"] == ()
    assert winner["created"] is True
    assert rejected["counts"] == (2, 3)
    assert rejected["sqlstates"] == ("40001",)
    assert rejected["created"] is False
    assert result["tasks"] == ("T001", "T002", winner["task"])
    with retry_demo.transaction(postgres_password) as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"public.{result['table']}",)).fetchone() == (None,)


def test_commit_failure_exhausts_attempts_and_backs_off(retry_demo, monkeypatch):
    """模拟提交失败，核对重试完整事务、离开上下文后退避及原异常传播。"""
    history = []
    failure = errors.SerializationFailure()

    @contextmanager
    def commit_fails(*args):
        """在事务体返回以后触发失败，模拟提交阶段。"""
        history.append("open")
        try:
            yield None
            raise failure
        finally:
            history.append("closed")

    monkeypatch.setattr(retry_demo, "transaction", commit_fails)
    monkeypatch.setattr(retry_demo, "monotonic", lambda: 0.0)
    monkeypatch.setattr(retry_demo, "uniform", lambda low, high: high / 2)
    monkeypatch.setattr(retry_demo, "sleep", lambda delay: history.append(delay))
    with pytest.raises(errors.SerializationFailure) as raised:
        retry_demo.retry_transaction("", lambda conn, attempt: history.append(attempt), base_delay=0.25)
    assert raised.value is failure
    assert history == ["open", 1, "closed", 0.125, "open", 2, "closed", 0.25, "open", 3, "closed"]


@pytest.mark.parametrize("ticks", [(0.0, 0.09), (0.0, 0.0, 0.11)])
def test_retry_time_budget(retry_demo, monkeypatch, ticks):
    """剩余时间不足或退避超时时均传播原错误，并保持仅一次尝试。"""
    attempts = []
    sleeps = []
    clock = iter(ticks)
    failure = errors.DeadlockDetected()

    @contextmanager
    def fake_transaction(*args):
        """为离线策略测试提供事务上下文。"""
        yield None

    def conflict(conn, attempt):
        """记录尝试次数并在事务体内触发死锁异常。"""
        attempts.append(attempt)
        raise failure

    monkeypatch.setattr(retry_demo, "transaction", fake_transaction)
    monkeypatch.setattr(retry_demo, "monotonic", lambda: next(clock))
    monkeypatch.setattr(retry_demo, "uniform", lambda low, high: 0.05)
    monkeypatch.setattr(retry_demo, "sleep", sleeps.append)
    with pytest.raises(errors.DeadlockDetected) as raised:
        retry_demo.retry_transaction("", conflict, time_budget=0.1)
    assert raised.value is failure
    assert attempts == [1]
    assert sleeps == ([0.05] if len(ticks) == 3 else [])


@pytest.mark.parametrize("error", [errors.LockNotAvailable, errors.UniqueViolation])
def test_other_errors_are_not_retried(retry_demo, monkeypatch, error):
    """55P03 与 23505 不会触发重试，调用者收到原始异常。"""
    attempts = []
    failure = error()

    @contextmanager
    def fake_transaction(*args):
        """为离线策略测试提供事务上下文。"""
        yield None

    def fail(conn, attempt):
        """记录唯一一次尝试后抛出指定异常。"""
        attempts.append(attempt)
        raise failure

    monkeypatch.setattr(retry_demo, "transaction", fake_transaction)
    with pytest.raises(error) as raised:
        retry_demo.retry_transaction("", fail)
    assert raised.value is failure
    assert attempts == [1]
