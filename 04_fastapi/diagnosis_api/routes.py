from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Path, Query, Request

from .schemas import DiagnosisRequest, DiagnosisResponse, ErrorResponse, HealthResponse, TaskStatus

health_router = APIRouter(tags=["健康检查"])
router = APIRouter(prefix="/diagnoses", tags=["诊断任务"])
TaskId = Annotated[str, Path(pattern=r"^T[0-9]{3,}$", max_length=32)]
INVALID = {422: {"model": ErrorResponse, "description": "参数校验失败"}}
MISSING = {404: {"model": ErrorResponse, "description": "任务不存在"}}


@health_router.get("/health", response_model=HealthResponse, summary="健康检查",
                   description="返回应用的存活状态。")
async def health():
    return {"status": "ok"}


@router.post("", status_code=202, response_model=DiagnosisResponse, responses=INVALID,
             summary="登记诊断任务", description="创建 pending 模拟记录。")
async def create(request: Request, body: Annotated[DiagnosisRequest, Body()]):
    return request.app.state.service.create(**body.model_dump())


@router.get("", response_model=list[DiagnosisResponse], responses=INVALID,
            summary="查询任务列表", description="按创建顺序返回记录，先筛选再分页。")
async def list_tasks(
    request: Request,
    status: Annotated[TaskStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return request.app.state.service.list(status, limit, offset)


@router.get("/{task_id}", response_model=DiagnosisResponse, responses=INVALID | MISSING,
            summary="查询单个任务", description="返回任务当前的模拟状态。")
async def get_task(request: Request, task_id: TaskId):
    task = request.app.state.service.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="TASK_NOT_FOUND")
    return task


@router.post(
    "/{task_id}/cancel", response_model=DiagnosisResponse,
    responses=INVALID | MISSING | {409: {"model": ErrorResponse, "description": "任务状态冲突"}},
    summary="取消任务", description="可取消 pending 或 running 任务，重复取消返回现有状态。",
)
async def cancel_task(request: Request, task_id: TaskId):
    return request.app.state.service.cancel(task_id)
