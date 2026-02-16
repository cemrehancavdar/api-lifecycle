"""Database engine, session management, and per-query timing instrumentation.

Uses SQLAlchemy core events (before_cursor_execute / after_cursor_execute) to measure
time spent in the database driver (asyncpg -> Postgres) separately from ORM overhead.
Timing state is stored in a contextvars token — safe for concurrent async requests.
"""

import contextvars
import os
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

# --- Config ---

_raw_url = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/bench_classic",
)
# Fly.io sets DATABASE_URL as postgres:// but SQLAlchemy needs postgresql+asyncpg://
if _raw_url.startswith("postgres://"):
    DATABASE_URL = _raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
elif _raw_url.startswith("postgresql://"):
    DATABASE_URL = _raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
else:
    DATABASE_URL = _raw_url
# asyncpg handles SSL differently — strip sslmode param
if "?sslmode=" in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.split("?sslmode=")[0]

POOL_SIZE = 20
MAX_OVERFLOW = 0

# Fly.io internal Postgres does not need SSL
_connect_args: dict = {}
if ".flycast" in DATABASE_URL or ".internal" in DATABASE_URL:
    _connect_args["ssl"] = False

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    pool_size=POOL_SIZE,
    max_overflow=MAX_OVERFLOW,
    connect_args=_connect_args,
)

session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# --- ORM Base ---


class Base(DeclarativeBase):
    pass


# --- Per-request timing accumulator ---


@dataclass
class QueryTimings:
    """Accumulates raw driver time across all queries in a single request."""

    raw_driver_ms: float = 0.0
    query_count: int = 0
    _cursor_start: float = 0.0


_request_timings: contextvars.ContextVar[QueryTimings | None] = contextvars.ContextVar(
    "_request_timings", default=None
)


def get_request_timings() -> QueryTimings:
    """Get or create the QueryTimings for the current request."""
    t = _request_timings.get()
    if t is None:
        t = QueryTimings()
        _request_timings.set(t)
    return t


def reset_request_timings() -> None:
    """Reset timings for the current request context."""
    _request_timings.set(QueryTimings())


# --- SQLAlchemy cursor event listeners ---
# Fire on sync_engine (the underlying engine inside AsyncEngine).


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    t = get_request_timings()
    t._cursor_start = time.perf_counter()


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    t = get_request_timings()
    elapsed_ms = (time.perf_counter() - t._cursor_start) * 1000.0
    t.raw_driver_ms += elapsed_ms
    t.query_count += 1


# --- Session dependencies ---


async def get_read_session() -> AsyncGenerator[AsyncSession]:
    """Read-only session: no commit overhead."""
    async with session_factory() as session:
        yield session


# --- Lifecycle ---


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    await engine.dispose()
