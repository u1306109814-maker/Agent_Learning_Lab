import asyncio
import threading

import httpx
import pytest
from fastapi import FastAPI


@pytest.mark.parametrize("mode", ["def", "direct", "to_thread"])
def test_blocking_call_execution_order(mode):
    async def verify():
        app = FastAPI()
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        entered = threading.Event()
        released = threading.Event()
        order = []

        def blocking():
            thread = threading.get_ident()
            order.append("entered")
            loop.call_soon_threadsafe(on_loop)
            entered.set()
            assert released.wait(3), "阻塞探针未收到释放信号"
            order.append("returned")
            return thread

        def on_loop():
            order.append("loop")
            released.set()

        def sync_endpoint():
            return blocking()

        async def direct_endpoint():
            return blocking()

        async def offloaded_endpoint():
            return await asyncio.to_thread(blocking)

        app.add_api_route("/", {
            "def": sync_endpoint, "direct": direct_endpoint, "to_thread": offloaded_endpoint,
        }[mode])
        controller = None
        if mode == "direct":
            # 用独立线程释放同步等待，避免让被阻塞的事件循环负责释放自己。
            def release_direct():
                if entered.wait(3):
                    released.set()

            controller = threading.Thread(target=release_direct)
            controller.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get("/")
                await asyncio.sleep(0)
        finally:
            if controller is not None:
                controller.join(4)
                assert not controller.is_alive()
        assert response.status_code == 200
        if mode == "direct":
            assert response.json() == loop_thread and order == ["entered", "returned", "loop"]
        else:
            assert response.json() != loop_thread and order == ["entered", "loop", "returned"]

    asyncio.run(verify())
