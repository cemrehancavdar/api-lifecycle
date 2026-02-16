"""Seed the database with real book data from Open Library.

Reads seed_data.json and inserts publishers, authors, and books.
Creates tables if they don't exist (safe to run before or after the server).

Usage:
    uv run seed.py                                          # local
    fly ssh console -C "python seed.py"                     # on Fly.io
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

# Import ORM Base so create_all knows the table definitions
sys.path.insert(0, str(Path(__file__).parent / "src"))
from database import Base  # noqa: E402

SEED_DATA_PATH = Path(__file__).parent / "seed_data.json"

_raw_url = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/bench_classic",
)
if _raw_url.startswith("postgres://"):
    DATABASE_URL = _raw_url.replace("postgres://", "postgresql+asyncpg://", 1)
elif _raw_url.startswith("postgresql://"):
    DATABASE_URL = _raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
else:
    DATABASE_URL = _raw_url
if "?sslmode=" in DATABASE_URL:
    DATABASE_URL = DATABASE_URL.split("?sslmode=")[0]


async def seed() -> None:
    connect_args: dict = {}
    if ".flycast" in DATABASE_URL or ".internal" in DATABASE_URL:
        connect_args["ssl"] = False
    engine = create_async_engine(DATABASE_URL, echo=False, connect_args=connect_args)

    with open(SEED_DATA_PATH) as f:
        data = json.load(f)

    publishers = data["publishers"]
    authors = data["authors"]
    books = data["books"]

    # Import ORM models so Base.metadata includes all tables
    import app  # noqa: F401

    # Create tables if they don't exist (idempotent)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with engine.begin() as conn:
        result = await conn.execute(text("SELECT COUNT(*) FROM books"))
        count = result.scalar_one()
        if count >= len(books):
            print(f"Already seeded ({count} books). Skipping.")
            await engine.dispose()
            return

        await conn.execute(text("DELETE FROM books"))
        await conn.execute(text("DELETE FROM authors"))
        await conn.execute(text("DELETE FROM publishers"))

        print(f"Seeding {len(publishers)} publishers...")
        for pub in publishers:
            await conn.execute(
                text("INSERT INTO publishers (id, name) VALUES (:id, :name)"),
                {"id": pub["id"], "name": pub["name"]},
            )

        print(f"Seeding {len(authors)} authors...")
        for author in authors:
            await conn.execute(
                text("INSERT INTO authors (id, name, publisher_id) VALUES (:id, :name, :pid)"),
                {"id": author["id"], "name": author["name"], "pid": author["publisher_id"]},
            )

        print(f"Seeding {len(books)} books...")
        for i, book in enumerate(books, 1):
            await conn.execute(
                text(
                    "INSERT INTO books (id, title, published_year, author_id) "
                    "VALUES (:id, :title, :year, :aid)"
                ),
                {
                    "id": i,
                    "title": book["title"],
                    "year": book["published_year"],
                    "aid": book["author_id"],
                },
            )

    await engine.dispose()
    stats = data["stats"]
    print(
        f"Done. Seeded {stats['total_publishers']} publishers, "
        f"{stats['total_authors']} authors, {stats['total_books']} books."
    )


if __name__ == "__main__":
    asyncio.run(seed())
