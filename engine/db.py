"""SQLite engine/session setup."""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from sqlmodel import Session, SQLModel, create_engine

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
DB_PATH = os.path.join(DATA_DIR, "portfolios.db")


def get_engine(db_path: str = DB_PATH):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    return create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})


_engine = None


def default_engine():
    global _engine
    if _engine is None:
        _engine = get_engine()
        SQLModel.metadata.create_all(_engine)
    return _engine


def init_db(engine=None) -> None:
    SQLModel.metadata.create_all(engine or default_engine())


@contextmanager
def get_session(engine=None) -> Iterator[Session]:
    with Session(engine or default_engine()) as session:
        yield session
