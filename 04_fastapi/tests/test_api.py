from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from diagnosis_api.dependencies import get_service
    from diagnosis_api.main import create_app
    from diagnosis_api.service import MemoryDiagnosisService

    @asynccontextmanager
    async def offline_lifespan(app):
        yield

    memory = MemoryDiagnosisService()
    replacement = SimpleNamespace(**{
        name: AsyncMock(wraps=getattr(memory, name)) for name in ("create", "get", "list", "cancel")
    })
    app = create_app(lifespan=offline_lifespan)
    app.state.service = memory
    app.dependency_overrides[get_service] = lambda: replacement
    with TestClient(app) as test_client:
        yield test_client


BASE = "/api/v1/diagnoses"
BODY = {"device_id": "STM32-01", "question": "检查串口"}


def assert_error(response, status, code):
    assert response.status_code == status
    data = response.json()
    assert set(data) == {"error_code", "message", "details"}
    assert data["error_code"] == code and data["message"]
    if status == 422:
        assert data["details"]
        assert all(set(item) == {"location", "type"} for item in data["details"])
    else:
        assert data["details"] is None


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200 and response.json() == {"status": "ok"}


def test_create_and_read_with_default_fields(client):
    created = client.post(BASE, json=BODY)
    assert created.status_code == 202
    task = created.json()
    assert task == {**BODY, "timeout": 30, "enable_mcp": False, "status": "pending", "task_id": "T004"}
    read = client.get(f"{BASE}/{task['task_id']}")
    assert read.status_code == 200 and read.json() == task


def test_explicit_body_and_filtering_internal_fields(client):
    body = {**BODY, "timeout": 45, "enable_mcp": True}
    response = client.post(BASE, json=body)
    assert response.status_code == 202
    task = response.json()
    assert {field: task[field] for field in body} == body
    stored = client.app.state.service.get(task["task_id"])
    assert {"thread_id", "remaining_budget"} <= stored.keys()
    handles = (task, client.get(f"{BASE}/{task['task_id']}").json(), client.get(BASE).json()[-1])
    assert all(not {"thread_id", "remaining_budget"} & item.keys() for item in handles)


def test_query_filters_before_pagination(client):
    ids = [client.post(BASE, json=BODY).json()["task_id"] for _ in range(3)]
    response = client.get(BASE, params={"status": "pending", "limit": 1, "offset": 1})
    assert response.status_code == 200
    assert [task["task_id"] for task in response.json()] == ids[1:2]
    assert client.get(BASE, params={"offset": 99}).json() == []


@pytest.mark.parametrize("body", [
    {"device_id": "STM32-01"}, {**BODY, "timeout": 0}, {**BODY, "timeout": 121},
    {**BODY, "device_id": ""}, {**BODY, "question": "x" * 501},
])
def test_invalid_body(client, body):
    assert_error(client.post(BASE, json=body), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"status": "unknown"}])
def test_invalid_query(client, params):
    assert_error(client.get(BASE, params=params), 422, "VALIDATION_ERROR")


def test_invalid_path_and_missing_task(client):
    assert_error(client.get(f"{BASE}/bad-id"), 422, "VALIDATION_ERROR")
    assert_error(client.get(f"{BASE}/T999"), 404, "TASK_NOT_FOUND")
    assert_error(client.post(f"{BASE}/T999/cancel"), 404, "TASK_NOT_FOUND")


def test_cancel_updates_task(client):
    task = client.post(BASE, json=BODY).json()
    url = f"{BASE}/{task['task_id']}"
    cancelled = client.post(f"{url}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert client.get(url).json() == cancelled.json()
    assert client.post(f"{url}/cancel").json() == cancelled.json()


def test_completed_cannot_be_cancelled_and_failed_reads_200(client):
    assert_error(client.post(f"{BASE}/T002/cancel"), 409, "TASK_NOT_CANCELLABLE")
    assert client.get(f"{BASE}/T002").json()["status"] == "completed"
    failed = client.get(f"{BASE}/T003")
    assert failed.status_code == 200 and failed.json()["status"] == "failed"


def test_openapi_and_documentation(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    document = response.json()
    paths = document["paths"]
    expected = {
        ("/health", "get"): {"200"},
        (BASE, "post"): {"202", "422"},
        (BASE, "get"): {"200", "422"},
        (f"{BASE}/{{task_id}}", "get"): {"200", "404", "422"},
        (f"{BASE}/{{task_id}}/cancel", "post"): {"200", "404", "409", "422"},
    }
    assert set(paths) == {path for path, _ in expected}
    for (path, method), statuses in expected.items():
        operation = paths[path][method]
        assert operation["tags"] and operation["summary"] and operation["description"]
        assert set(operation["responses"]) == statuses
        for status in statuses - {"200", "202"}:
            response = operation["responses"][status]
            assert response["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    assert {"DiagnosisRequest", "DiagnosisResponse", "ErrorResponse"} <= document["components"]["schemas"].keys()
    for path, marker in (("/docs", "Swagger UI"), ("/redoc", "ReDoc")):
        page = client.get(path)
        assert page.status_code == 200 and marker.lower() in page.text.lower()
