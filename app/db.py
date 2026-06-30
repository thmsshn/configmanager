from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings


def create_db_engine() -> Engine:
    """
    Создаёт SQLAlchemy engine с корректными параметрами
    для SQLite и для серверных СУБД.
    """

    engine_kwargs: dict = {
        "echo": settings.db_echo,
        "pool_pre_ping": settings.db_pool_pre_ping,
        "future": True,
    }

    if settings.is_sqlite:
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    else:
        engine_kwargs["pool_timeout"] = settings.db_pool_timeout

    new_engine = create_engine(
        settings.database_url,
        **engine_kwargs,
    )

    if settings.is_postgres:
        @event.listens_for(new_engine, "connect")
        def _set_pg_timeouts(dbapi_connection, connection_record):  # noqa: ARG001
            cursor = dbapi_connection.cursor()
            cursor.execute(
                "SET statement_timeout = %s", (settings.db_statement_timeout_ms,)
            )
            cursor.execute(
                "SET lock_timeout = %s", (settings.db_lock_timeout_ms,)
            )
            cursor.close()

    return new_engine


engine = create_db_engine()

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
    future=True,
)


def create_session() -> Session:
    """
    Создаёт обычную SQLAlchemy-сессию.
    Используется вне FastAPI, например в worker'е.
    """
    return SessionLocal()


def get_db() -> Generator[Session, None, None]:
    """
    Dependency для FastAPI.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
