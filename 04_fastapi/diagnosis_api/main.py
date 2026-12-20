from fastapi import FastAPI

from .exceptions import register_error_handlers
from .routes import health_router, router
from .service import DiagnosisService


def create_app() -> FastAPI:
    app = FastAPI(title="STM32 模拟诊断 API", version="1.0.0")
    app.state.service = DiagnosisService()
    app.include_router(health_router)
    app.include_router(router, prefix="/api/v1")
    register_error_handlers(app)
    return app


app = create_app()
