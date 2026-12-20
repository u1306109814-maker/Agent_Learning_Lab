"""模拟任务状态与取消规则。"""

from .domain_errors import TaskCannotBeCancelled, TaskNotFound


class DiagnosisService:
    def __init__(self) -> None:
        self._tasks = {}
        for status in ("running", "completed", "failed"):
            task = self.create("STM32-DEMO", f"{status} 状态示例", 30, False)
            task["status"] = status

    def create(self, device_id: str, question: str, timeout: int, enable_mcp: bool) -> dict:
        task_id = f"T{len(self._tasks) + 1:03d}"
        task = {
            "task_id": task_id, "device_id": device_id, "question": question,
            "timeout": timeout, "enable_mcp": enable_mcp, "status": "pending",
            "thread_id": f"internal-{task_id}", "remaining_budget": 8,
        }
        self._tasks[task_id] = task
        return task

    def get(self, task_id: str) -> dict | None:
        return self._tasks.get(task_id)

    def list(self, status: str | None, limit: int, offset: int) -> list[dict]:
        matching = [task for task in self._tasks.values() if status is None or task["status"] == status]
        return matching[offset:offset + limit]

    def cancel(self, task_id: str) -> dict:
        task = self.get(task_id)
        if task is None:
            raise TaskNotFound()
        if task["status"] in {"completed", "failed"}:
            raise TaskCannotBeCancelled()
        task["status"] = "cancelled"
        return task
