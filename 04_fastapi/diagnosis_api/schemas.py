from typing import Literal

from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "running", "completed", "failed", "cancelled"]


class DiagnosisRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=500)
    timeout: int = Field(default=30, ge=1, le=120)
    enable_mcp: bool = False


class DiagnosisResponse(DiagnosisRequest):
    task_id: str
    status: TaskStatus


class HealthResponse(BaseModel):
    status: Literal["ok"]


class ValidationIssue(BaseModel):
    location: list[str | int]
    type: str


class ErrorResponse(BaseModel):
    error_code: str
    message: str
    details: list[ValidationIssue] | None = None
