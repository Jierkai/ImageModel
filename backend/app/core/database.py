from __future__ import annotations

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


def _make_engine(database_url: str) -> Engine:
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
    eng = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )
    if is_sqlite:
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()
    return eng


_settings = get_settings()
engine: Engine = _make_engine(_settings.resolved_database_url)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def reconfigure_database(database_url: str) -> Engine:
    """Re-bind the module engine and existing SessionLocal in-place (used in tests)."""
    global engine
    engine.dispose()
    engine = _make_engine(database_url)
    SessionLocal.configure(bind=engine)
    init_db()
    return engine


def init_db() -> None:
    import app.models.orm  # noqa: F401 — ensure models are registered on Base.metadata
    Base.metadata.create_all(bind=engine)
    _run_lightweight_migrations()


def _run_lightweight_migrations() -> None:
    """Safely add new columns to existing local SQLite/PostgreSQL tables without dropping data."""
    inspector = inspect(engine)
    if "buildings" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("buildings")}
        if "source_task_id" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE buildings ADD COLUMN source_task_id VARCHAR(36)"))
                conn.execute(
                    text("CREATE INDEX IF NOT EXISTS ix_buildings_source_task_id ON buildings (source_task_id)")
                )


def reclaim_sqlite_space(vacuum: bool = True) -> None:
    """Checkpoint WAL and optionally VACUUM SQLite database so deleted records immediately free disk space."""
    if engine.dialect.name != "sqlite":
        return
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
            if vacuum:
                conn.execute(text("VACUUM"))
    except Exception:
        pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
