"""FastAPI application: models, schemas, routes, and lifecycle timing.

A book catalog API instrumented to measure where request time goes:
  - Framework overhead (routing, DI, middleware)
  - Database driver time (asyncpg <-> Postgres)
  - ORM overhead (SQLAlchemy query build + result mapping)
  - Serialization (Pydantic model construction + model_dump)
  - JSON encoding (stdlib json.dumps via JSONResponse)

Every response carries timing headers so the client can compute network latency.
"""

import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ForeignKey, String, func, select
from sqlalchemy.ext.associationproxy import association_proxy
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload

from database import (
    Base,
    close_db,
    get_read_session,
    get_request_timings,
    init_db,
    reset_request_timings,
)
from middleware import TimingMiddleware

# ---------------------------------------------------------------------------
# ORM Models
# ---------------------------------------------------------------------------


class Publisher(Base):
    __tablename__ = "publishers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    authors: Mapped[list["Author"]] = relationship(back_populates="publisher", lazy="raise")


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    publisher_id: Mapped[int] = mapped_column(ForeignKey("publishers.id"), index=True)
    publisher: Mapped["Publisher"] = relationship(back_populates="authors", lazy="raise")
    books: Mapped[list["Book"]] = relationship(back_populates="author", lazy="raise")
    publisher_name = association_proxy("publisher", "name")


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(500))
    published_year: Mapped[int | None] = mapped_column(default=None)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id"), index=True)
    author: Mapped["Author"] = relationship(back_populates="books", lazy="raise")
    author_name = association_proxy("author", "name")
    publisher_name = association_proxy("author", "publisher_name")


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------


class HealthResponse(BaseModel):
    status: str


class PublisherBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


class AuthorBookBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    published_year: int | None


class AuthorDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    publisher: PublisherBrief
    books: list[AuthorBookBrief]


class BookDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    published_year: int | None
    author_name: str
    publisher_name: str
    author: AuthorDetail


class BookListResponse(BaseModel):
    items: list[BookDetail]
    total: int
    page: int
    per_page: int


# ---------------------------------------------------------------------------
# Response helper — times serialization and encoding separately
# ---------------------------------------------------------------------------


def _instrumented_response(
    data: BaseModel,
    *,
    db_total_ms: float,
    serialize_ms: float,
) -> JSONResponse:
    timings = get_request_timings()

    # Pydantic model -> dict
    t_dump = time.perf_counter()
    body = data.model_dump(mode="json")
    dump_ms = (time.perf_counter() - t_dump) * 1000.0
    serialize_ms += dump_ms

    # dict -> JSON bytes (stdlib json via JSONResponse)
    t_encode = time.perf_counter()
    resp = JSONResponse(content=body)
    encode_ms = (time.perf_counter() - t_encode) * 1000.0

    orm_overhead_ms = max(0.0, db_total_ms - timings.raw_driver_ms)
    body_size = len(resp.body) if resp.body else 0

    resp.headers["X-DB-Total"] = f"{db_total_ms:.3f}"
    resp.headers["X-DB-Driver"] = f"{timings.raw_driver_ms:.3f}"
    resp.headers["X-DB-ORM-Overhead"] = f"{orm_overhead_ms:.3f}"
    resp.headers["X-DB-Query-Count"] = str(timings.query_count)
    resp.headers["X-Serialize"] = f"{serialize_ms:.3f}"
    resp.headers["X-Encode"] = f"{encode_ms:.3f}"
    resp.headers["X-Response-Size"] = str(body_size)
    return resp


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api")


@router.get("/health")
async def health_check() -> JSONResponse:
    reset_request_timings()
    return _instrumented_response(HealthResponse(status="ok"), db_total_ms=0.0, serialize_ms=0.0)


@router.get("/books")
async def list_books(
    session: AsyncSession = Depends(get_read_session),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=100),
) -> JSONResponse:
    reset_request_timings()

    t_db = time.perf_counter()
    count_result = await session.execute(select(func.count(Book.id)))
    total = count_result.scalar_one()

    offset = (page - 1) * per_page
    result = await session.execute(
        select(Book)
        .options(
            selectinload(Book.author).selectinload(Author.publisher),
            selectinload(Book.author).selectinload(Author.books),
        )
        .order_by(Book.published_year.desc(), Book.id.desc())
        .offset(offset)
        .limit(per_page)
    )
    books = result.scalars().all()
    db_total_ms = (time.perf_counter() - t_db) * 1000.0

    t_ser = time.perf_counter()
    items = [BookDetail.model_validate(book) for book in books]
    resp_data = BookListResponse(items=items, total=total, page=page, per_page=per_page)
    serialize_ms = (time.perf_counter() - t_ser) * 1000.0

    return _instrumented_response(resp_data, db_total_ms=db_total_ms, serialize_ms=serialize_ms)


# N+1 endpoint MUST be before /books/{book_id} to avoid route collision
@router.get("/books/n-plus-one")
async def list_books_n_plus_one(
    session: AsyncSession = Depends(get_read_session),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=100, ge=1, le=100),
) -> JSONResponse:
    reset_request_timings()

    t_db = time.perf_counter()
    count_result = await session.execute(select(func.count(Book.id)))
    total = count_result.scalar_one()

    offset = (page - 1) * per_page
    result = await session.execute(
        select(Book)
        .order_by(Book.published_year.desc(), Book.id.desc())
        .offset(offset)
        .limit(per_page)
    )
    books = result.scalars().all()

    # N+1: for each of the 100 books, fire 3 individual queries
    items_data = []
    for book in books:
        author_result = await session.execute(select(Author).where(Author.id == book.author_id))
        author = author_result.scalar_one()

        pub_result = await session.execute(
            select(Publisher).where(Publisher.id == author.publisher_id)
        )
        publisher = pub_result.scalar_one()

        books_result = await session.execute(select(Book).where(Book.author_id == author.id))
        author_books = books_result.scalars().all()

        items_data.append((book, author, publisher, author_books))
    db_total_ms = (time.perf_counter() - t_db) * 1000.0

    t_ser = time.perf_counter()
    result_items = [
        BookDetail(
            id=book.id,
            title=book.title,
            published_year=book.published_year,
            author_name=author.name,
            publisher_name=publisher.name,
            author=AuthorDetail(
                id=author.id,
                name=author.name,
                publisher=PublisherBrief(id=publisher.id, name=publisher.name),
                books=[
                    AuthorBookBrief(id=b.id, title=b.title, published_year=b.published_year)
                    for b in author_books
                ],
            ),
        )
        for book, author, publisher, author_books in items_data
    ]
    resp_data = BookListResponse(items=result_items, total=total, page=page, per_page=per_page)
    serialize_ms = (time.perf_counter() - t_ser) * 1000.0

    return _instrumented_response(resp_data, db_total_ms=db_total_ms, serialize_ms=serialize_ms)


@router.get("/books/{book_id}")
async def get_book(
    book_id: int,
    session: AsyncSession = Depends(get_read_session),
) -> JSONResponse:
    reset_request_timings()

    t_db = time.perf_counter()
    result = await session.execute(
        select(Book)
        .where(Book.id == book_id)
        .options(
            selectinload(Book.author).selectinload(Author.publisher),
            selectinload(Book.author).selectinload(Author.books),
        )
    )
    book = result.scalar_one_or_none()
    db_total_ms = (time.perf_counter() - t_db) * 1000.0

    if book is None:
        raise HTTPException(status_code=404, detail="Book not found")

    t_ser = time.perf_counter()
    book_resp = BookDetail.model_validate(book)
    serialize_ms = (time.perf_counter() - t_ser) * 1000.0

    return _instrumented_response(book_resp, db_total_ms=db_total_ms, serialize_ms=serialize_ms)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    await init_db()
    yield
    await close_db()


app = FastAPI(
    title="API Lifecycle Measurement",
    description="FastAPI + SQLAlchemy 2.0 + asyncpg with granular timing headers",
    lifespan=lifespan,
)

app.add_middleware(TimingMiddleware)
app.include_router(router)
