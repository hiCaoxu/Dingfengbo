"""本地 SQLite 会话与建库。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session, sessionmaker

from ..config import DB_PATH
from .engine import create_sqlite_engine
from .migrations import initialize_schema

DB_PATH.parent.mkdir(parents=True, exist_ok=True)
engine = create_sqlite_engine(DB_PATH)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)

def init_db() -> None:
    # 客户端不分配 sync_seq（由服务端统一发号），启动时不必逐行补号。
    initialize_schema(engine, assign_sequences=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
