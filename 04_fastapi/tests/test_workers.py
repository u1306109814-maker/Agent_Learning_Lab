"""两个真实 Uvicorn Worker 共用监听套接字，各自管理数据库资源。"""

import asyncio
import multiprocessing as mp
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager
from time import monotonic, sleep
from uuid import uuid4

import httpx
import uvicorn

BASE = "/api/v1/diagnoses"


def serve_worker(settings, listener, stop, sender):
    from sqlalchemy import text

    from diagnosis_api.database import database_lifespan, selector_loop
    from diagnosis_api.main import create_app

    @asynccontextmanager
    async def lifespan(app):
        async with database_lifespan(app):
            pool = app.state.engine.pool
            yield
        sender.send((os.getpid(), pool.checkedout(), pool.checkedin()))

    app = create_app(settings, lifespan=lifespan)
    instance = uuid4().hex

    @app.middleware("http")
    async def identify_worker(request, call_next):
        response = await call_next(request)
        response.headers["X-Test-Worker"] = str(os.getpid())
        return response

    @app.get("/__worker", include_in_schema=False)
    async def worker_probe():
        async with app.state.engine.connect() as conn:
            backend = await conn.scalar(text("SELECT pg_backend_pid()"))
        return {"pid": os.getpid(), "state": instance, "engine": id(app.state.engine),
                "pool": id(app.state.engine.pool), "backend": backend}

    async def serve():
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_keep_alive=30))

        async def watch_stop():
            while not stop.is_set():
                await asyncio.sleep(0.025)
            server.should_exit = True

        watcher = asyncio.create_task(watch_stop())
        try:
            await server.serve(sockets=[listener])
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    with listener, sender:
        asyncio.run(serve(), loop_factory=selector_loop)


def test_real_uvicorn_workers_share_data_and_close_their_pools(pg_lab):
    context = mp.get_context("spawn")
    stop = context.Event()
    processes = []
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        reports = []
        try:
            for _ in range(2):
                receiver, sender = context.Pipe(duplex=False)
                stack.enter_context(receiver)
                with sender:
                    process = context.Process(target=serve_worker, args=(pg_lab, listener, stop, sender))
                    process.start()
                processes.append(process)
                reports.append(receiver)
            listener.close()

            clients = {}
            deadline = monotonic() + 15
            with ExitStack() as connections:
                while len(clients) < 2 and monotonic() < deadline:
                    candidate = httpx.Client(base_url=address, timeout=1, trust_env=False)
                    try:
                        response = candidate.get("/__worker")
                        response.raise_for_status()
                        data = response.json()
                    except httpx.RequestError:
                        candidate.close()
                        sleep(0.025)
                        continue
                    except BaseException:
                        candidate.close()
                        raise
                    if data["pid"] in clients:
                        candidate.close()
                        sleep(0.025)
                    else:
                        connections.callback(candidate.close)
                        clients[data["pid"]] = (candidate, data)
                assert set(clients) == {process.pid for process in processes}
                (first_pid, (first, a)), (second_pid, (second, b)) = clients.items()
                assert a["state"] != b["state"] and a["backend"] != b["backend"]
                docs = first.get("/docs")
                assert docs.status_code == 200 and "Swagger UI" in docs.text
                created = first.post(BASE, json={"device_id": "WORKER", "question": "共享数据验证"})
                assert created.status_code == 202
                assert created.headers["X-Test-Worker"] == str(first_pid)
                url = f"{BASE}/{created.json()['task_id']}"
                read = second.get(url)
                assert read.status_code == 200 and read.json() == created.json()
                assert read.headers["X-Test-Worker"] == str(second_pid)
                with ThreadPoolExecutor(max_workers=2) as threads:
                    requests = [threads.submit(client.post, f"{url}/cancel") for client in (first, second)]
                    results = [request.result(timeout=5) for request in requests]
                assert {int(response.headers["X-Test-Worker"]) for response in results} == set(clients)
                assert all(response.status_code == 200 and response.json()["status"] == "cancelled"
                           for response in results)
                print("Uvicorn 双 Worker", address, a, b)

            stop.set()
            for process in processes:
                process.join(8)
                assert process.exitcode == 0
            closed = [receiver.recv() for receiver in reports if receiver.poll(1)]
            assert sorted(closed) == sorted((pid, 0, 0) for pid in clients)
            print("Worker Lifespan 已释放连接池", closed)
        finally:
            stop.set()
            for process in processes:
                process.join(3)
                if process.is_alive():
                    process.terminate()
                    process.join(3)
                if process.is_alive():
                    process.kill()
                    process.join(3)
                if not process.is_alive():
                    process.close()
