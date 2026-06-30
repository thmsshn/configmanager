from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import BatchModel, ReconfigurationTaskModel


class TaskRepository:
    """
    Репозиторий для работы с задачами реконфигурации.
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, task: ReconfigurationTaskModel) -> ReconfigurationTaskModel:
        self.db.add(task)
        self.db.commit()
        self.db.refresh(task)
        return task

    def save(self, task: ReconfigurationTaskModel) -> ReconfigurationTaskModel:
        """
        Сохраняет изменения по задаче.
        """
        self.db.add(task)
        self.db.commit()
        self.db.refresh(task)
        return task

    def refresh(self, task: ReconfigurationTaskModel) -> None:
        """
        Обновляет объект задачи из БД.
        """
        self.db.refresh(task)

    def get_by_id(self, task_id: str) -> ReconfigurationTaskModel | None:
        stmt = (
            select(ReconfigurationTaskModel)
            .options(
                selectinload(ReconfigurationTaskModel.batches).selectinload(BatchModel.actions),
                selectinload(ReconfigurationTaskModel.checkpoints),
                selectinload(ReconfigurationTaskModel.execution_logs),
            )
            .where(ReconfigurationTaskModel.id == task_id)
        )

        return self.db.execute(stmt).scalars().first()

    def list_all(self) -> list[ReconfigurationTaskModel]:
        stmt = select(ReconfigurationTaskModel).order_by(ReconfigurationTaskModel.created_at.desc())
        return list(self.db.execute(stmt).scalars().all())