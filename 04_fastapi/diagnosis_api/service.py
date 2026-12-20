"""模拟任务状态与取消规则。"""

from .domain_errors import TaskCannotBeCancelled, TaskNotFound
from .repository import MAX_BIGINT, DiagnosisRepository


class MemoryDiagnosisService:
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


def parse_id(task_id: str) -> int | None:
    if not task_id.startswith("T") or not task_id[1:].isascii() or not task_id[1:].isdigit():
        return None
    digits = task_id[1:]
    if len(digits) > 19:
        return None
    value = int(digits)
    return value if 0 < value <= MAX_BIGINT and task_id == f"T{value:03d}" else None


def serialize(task):
    task_id = f"T{task.id:03d}"
    return {
        "task_id": task_id, "device_id": task.device_id, "question": task.question,
        "timeout": task.timeout, "enable_mcp": task.enable_mcp, "status": task.status,
        "thread_id": f"internal-{task_id}", "remaining_budget": 8,
    }


class DiagnosisService:
    def __init__(self, session):
        self.session = session
        self.repository = DiagnosisRepository(session)

    async def create(self, **fields):
        async with self.session.begin():
            task = self.repository.add(**fields)
            await self.session.flush()
            result = serialize(task)
        return result

    async def get(self, task_id):
        async with self.session.begin():
            task = await self.repository.get(parse_id(task_id))
            return serialize(task) if task is not None else None

    async def list(self, status, limit, offset):
        async with self.session.begin():
            return [serialize(task) for task in await self.repository.list(status, limit, offset)]

    async def cancel(self, task_id):
        number = parse_id(task_id)
        async with self.session.begin():
            task = await self.repository.transition(number, ("pending", "running"), "cancelled")
            if task is None:
                task = await self.repository.get(number)
                if task is None:
                    raise TaskNotFound()
                if task.status != "cancelled":
                    raise TaskCannotBeCancelled()
            return serialize(task)


async def run_simulated_diagnosis(factory, task_id, simulate):
    """模拟等待放在两个短事务之间，回调只接收普通数据。"""
    number = parse_id(task_id)
    async with factory() as session, session.begin():
        task = await DiagnosisRepository(session).transition(number, ("pending",), "running")
        if task is None:
            return False
        data = serialize(task)
    result = await simulate(data)
    async with factory() as session, session.begin():
        updated = await DiagnosisRepository(session).transition(number, ("running",), "completed", result=result)
        return updated is not None
