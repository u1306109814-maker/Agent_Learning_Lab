from fastapi import FastAPI

from .database import database_lifespan
from .exceptions import register_error_handlers
from .routes import health_router, router


def create_app(settings=None, *, lifespan=database_lifespan) -> FastAPI:
    app = FastAPI(title="STM32 模拟诊断 API", version="1.0.0", lifespan=lifespan)
    app.state.database_settings = settings
    app.include_router(health_router)
    app.include_router(router, prefix="/api/v1")
    register_error_handlers(app)
    return app


app = create_app()
