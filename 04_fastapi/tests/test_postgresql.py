import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlalchemy import event, select

BASE = "/api/v1/diagnoses"
BODY = {"device_id": "STM32-TEST", "question": "验证短事务"}


@asynccontextmanager
async def running_app(settings):
    from diagnosis_api.main import create_app

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pool = app.state.engine.pool
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            yield app, client
        assert pool.checkedout() == 0
    assert pool.checkedout() == pool.checkedin() == 0


def run(experiment):
    from diagnosis_api.database import selector_loop

    asyncio.run(experiment(), loop_factory=selector_loop)


def test_http_commit_read_filter_and_cancel(pg_lab):
    from diagnosis_api.models import DiagnosisTask

    async def verify():
        async with running_app(pg_lab) as (app, client):
            created = await client.post(BASE, json=BODY)
            assert created.status_code == 202
            task = created.json()
            async with app.state.session_factory() as session:
                row = await session.get(DiagnosisTask, int(task["task_id"][1:]))
                assert row.question == BODY["question"] and row.status == "pending"
            assert (await client.get(f"{BASE}/{task['task_id']}")).json() == task
            page = await client.get(BASE, params={"status": "pending", "limit": 1})
            assert page.json() == [task]
            assert (await client.get(BASE, params={"status": "pending", "offset": 1})).json() == []
            huge_offset = await client.get(BASE, params={"offset": str(2**63)})
            assert huge_offset.status_code == 200 and huge_offset.json() == []
            assert (await client.post(f"{BASE}/T002/cancel")).status_code == 409
            cancelled = await client.post(f"{BASE}/{task['task_id']}/cancel")
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            assert app.state.engine.pool.checkedout() == 0

    run(verify)


def test_flush_failure_rolls_back_and_returns_connection(pg_lab):
    from diagnosis_api.models import DiagnosisTask

    async def verify():
        async with running_app(pg_lab) as (app, client):
            factory = app.state.session_factory

            def failing_factory():
                session = factory()

                @event.listens_for(session.sync_session, "after_flush", once=True)
                def fail_after_insert(*args):
                    raise RuntimeError("flush rollback probe")

                return session

            app.state.session_factory = failing_factory
            with pytest.raises(RuntimeError, match="flush rollback probe"):
                await client.post(BASE, json=BODY)
            assert app.state.engine.pool.checkedout() == 0
            async with factory() as session:
                found = await session.scalar(select(DiagnosisTask.id).where(DiagnosisTask.question == BODY["question"]))
                assert found is None

    run(verify)


def test_concurrent_creates_and_idempotent_cancels(pg_lab):
    async def verify():
        async with running_app(pg_lab) as (_, client):
            results = await asyncio.gather(*(client.post(BASE, json=BODY) for _ in range(12)))
            assert all(response.status_code == 202 for response in results)
            ids = [response.json()["task_id"] for response in results]
            assert len(set(ids)) == 12
            page = await client.get(BASE, params={"status": "pending", "limit": 5, "offset": 2})
            assert [int(item["task_id"][1:]) for item in page.json()] == sorted(int(item[1:]) for item in ids)[2:7]
            calls = await asyncio.gather(*(client.post(f"{BASE}/{ids[0]}/cancel") for _ in range(4)))
            assert all(response.status_code == 200 and response.json()["status"] == "cancelled" for response in calls)

    run(verify)


def test_simulation_uses_short_transactions_and_cannot_overwrite_cancel(pg_lab):
    from diagnosis_api.models import DiagnosisTask
    from diagnosis_api.service import run_simulated_diagnosis

    async def verify():
        async with running_app(pg_lab) as (app, client):
            real_factory = app.state.session_factory
            sessions = []

            def recording_factory():
                session = real_factory()
                sessions.append(session)
                return session

            app.state.session_factory = recording_factory
            task_id = (await client.post(BASE, json=BODY)).json()["task_id"]
            waiting, resume = asyncio.Event(), asyncio.Event()

            async def simulate(data):
                assert data["task_id"] == task_id and data["status"] == "running"
                assert app.state.engine.pool.checkedout() == 0
                assert not sessions[-1].in_transaction()
                waiting.set()
                await resume.wait()
                return "已生成模拟结果"

            async with asyncio.TaskGroup() as group:
                job = group.create_task(run_simulated_diagnosis(recording_factory, task_id, simulate))
                async with asyncio.timeout(5):
                    await waiting.wait()
                response = await client.post(f"{BASE}/{task_id}/cancel")
                assert response.json()["status"] == "cancelled"
                resume.set()
            assert job.result() is False
            assert len(sessions) == len({id(session) for session in sessions}) == 4
            assert all(not session.in_transaction() for session in sessions)
            assert (await client.get(f"{BASE}/{task_id}")).json()["status"] == "cancelled"
            other = (await client.post(BASE, json=BODY)).json()["task_id"]

            async def immediate(data):
                assert app.state.engine.pool.checkedout() == 0
                return "模拟诊断完成"

            assert await run_simulated_diagnosis(recording_factory, other, immediate)
            public = (await client.get(f"{BASE}/{other}")).json()
            assert public["status"] == "completed" and "result" not in public
            async with real_factory() as session:
                cancelled = await session.get(DiagnosisTask, int(task_id[1:]))
                completed = await session.get(DiagnosisTask, int(other[1:]))
                assert cancelled.result is None and completed.result == "模拟诊断完成"

    run(verify)
