from sqlalchemy import select, update

from .models import DiagnosisTask

MAX_BIGINT = 2**63 - 1


class DiagnosisRepository:
    def __init__(self, session):
        self.session = session

    def add(self, **fields):
        task = DiagnosisTask(**fields)
        self.session.add(task)
        return task

    async def get(self, task_id):
        return await self.session.get(DiagnosisTask, task_id) if task_id is not None else None

    async def list(self, status, limit, offset):
        # 现有接口接受任意非负 offset，超出 PostgreSQL bigint 时结果必为空。
        if offset > MAX_BIGINT:
            return []
        statement = select(DiagnosisTask).order_by(DiagnosisTask.id).offset(offset).limit(limit)
        if status is not None:
            statement = statement.where(DiagnosisTask.status == status)
        return (await self.session.scalars(statement)).all()

    async def transition(self, task_id, expected, target, **fields):
        if task_id is None:
            return None
        return await self.session.scalar(
            update(DiagnosisTask).where(DiagnosisTask.id == task_id, DiagnosisTask.status.in_(expected))
            .values(status=target, **fields).returning(DiagnosisTask)
        )
