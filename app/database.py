"""SQLite engine / session setup.

The whole service is a single SQLite file.  Writers take an immediate write
lock (``BEGIN IMMEDIATE``) so that a detail row and the aggregate counters it
feeds are always updated inside one serialized transaction.  WAL keeps readers
from blocking writers; ``synchronous=FULL`` makes committed results durable
across a crash/restart.
"""
from __future__ import annotations

import os

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DB_PATH = os.environ.get("DB_PATH", "/data/handover.db")

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
    future=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cur = dbapi_connection.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=FULL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from app import models  # noqa: F401  (register tables on Base)

    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    Base.metadata.create_all(bind=engine)


def begin_write(db: Session) -> None:
    """Open a serialized read-write transaction (one writer per database)."""
    db.execute(text("BEGIN IMMEDIATE"))


def begin_read(db: Session) -> None:
    """Open a snapshot read transaction so multi-row reads see one commit."""
    db.execute(text("BEGIN"))
