import asyncio
from typing import Annotated
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Depends, HTTPException
from fastapi.testclient import TestClient


def test_lifespan_reuses_and_releases_resources(monkeypatch):
    from diagnosis_api import database
    from diagnosis_api.main import create_app

    engine = Mock(dispose=AsyncMock())
    factory = object()
    monkeypatch.setattr(database, "make_engine", Mock(return_value=engine))
    monkeypatch.setattr(database, "async_sessionmaker", Mock(return_value=factory))
    monkeypatch.setattr(database, "prepare", AsyncMock())
    app = create_app(settings=object())
    with TestClient(app) as client:
        for _ in range(2):
            assert client.get("/health").status_code == 200
            assert app.state.engine is engine and app.state.session_factory is factory
        engine.dispose.assert_not_awaited()
    database.make_engine.assert_called_once()
    database.prepare.assert_awaited_once_with(engine)
    engine.dispose.assert_awaited_once()
    assert app.state.engine is None and app.state.session_factory is None


def test_partial_startup_failure_disposes_engine(monkeypatch):
    from diagnosis_api import database
    from diagnosis_api.main import create_app

    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(database, "make_engine", Mock(return_value=engine))
    monkeypatch.setattr(database, "async_sessionmaker", Mock())
    monkeypatch.setattr(database, "prepare", AsyncMock(side_effect=RuntimeError("startup probe")))
    app = create_app(settings=object())
    with pytest.raises(RuntimeError, match="startup probe"), TestClient(app):
        pytest.fail("初始化失败时不应开始服务")
    engine.dispose.assert_awaited_once()
    assert app.state.engine is None and app.state.session_factory is None


def test_dependency_cache_order_and_yield_cleanup():
    from contextlib import asynccontextmanager

    from diagnosis_api.dependencies import get_service, get_session, get_session_factory
    from diagnosis_api.main import create_app

    events = []

    @asynccontextmanager
    async def offline(app):
        yield

    @asynccontextmanager
    async def factory():
        number = sum(name == "open" for name, _ in events) + 1
        session = object()
        events.append(("open", number))
        try:
            yield session
        finally:
            events.append(("close", number))

    async def factory_dependency():
        events.append(("factory", None))
        return factory

    app = create_app(lifespan=offline)
    app.dependency_overrides[get_session_factory] = factory_dependency

    @app.get("/probe")
    async def probe(
        service: Annotated[object, Depends(get_service)],
        cached: Annotated[object, Depends(get_session)],
        uncached: Annotated[object, Depends(get_session, use_cache=False)],
        fail: bool = False,
    ):
        events.append(("route", None))
        assert service.session is cached and cached is not uncached
        if fail:
            raise HTTPException(409)
        return {"ok": True}

    with TestClient(app) as client:
        assert client.get("/probe").status_code == 200
        assert client.get("/probe?fail=true").status_code == 409
    assert events == [
        ("factory", None), ("open", 1), ("open", 2), ("route", None), ("close", 2), ("close", 1),
        ("factory", None), ("open", 3), ("open", 4), ("route", None), ("close", 4), ("close", 3),
    ]
