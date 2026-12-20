"""业务异常及其统一 HTTP 响应。"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .schemas import ErrorResponse, ValidationIssue


from .domain_errors import TaskCannotBeCancelled, TaskNotFound


def error_response(status: int, code: str, message: str, details=None, headers=None):
    body = ErrorResponse(error_code=code, message=message, details=details)
    return JSONResponse(status_code=status, content=body.model_dump(), headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            code, message = ("TASK_NOT_FOUND", "诊断任务不存在") if exc.detail == "TASK_NOT_FOUND" else (
                "NOT_FOUND", "请求的资源不存在",
            )
        else:
            code, message = "HTTP_ERROR", "请求无法处理"
        return error_response(exc.status_code, code, message, headers=exc.headers)

    @app.exception_handler(TaskNotFound)
    async def missing_task(request: Request, exc: TaskNotFound):
        return error_response(404, "TASK_NOT_FOUND", "诊断任务不存在")

    @app.exception_handler(TaskCannotBeCancelled)
    async def task_conflict(request: Request, exc: TaskCannotBeCancelled):
        return error_response(409, "TASK_NOT_CANCELLABLE", "当前任务状态不允许取消")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        details = [
            ValidationIssue(location=list(issue["loc"]), type=issue["type"])
            for issue in exc.errors()
        ]
        return error_response(422, "VALIDATION_ERROR", "请求参数校验失败", details)
