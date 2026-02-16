# API Lifecycle Measurement

An instrumented FastAPI application that measures where API request time actually goes. Built for the blog post ["Your Framework Doesn't Matter"](https://cemrehan.com/2026/02/16/your-framework-may-not-matter/).

## What This Measures

Every API response carries timing headers breaking down the request lifecycle:

| Header | What it measures |
|---|---|
| `X-Total-Server` | Total time inside the Python process |
| `X-Framework` | FastAPI routing + dependency injection + middleware |
| `X-DB-Total` | Total time in `session.execute()` calls |
| `X-DB-Driver` | Raw asyncpg ↔ Postgres time (from cursor events) |
| `X-DB-ORM-Overhead` | ORM overhead = DB-Total - DB-Driver |
| `X-Serialize` | Pydantic model construction + `model_dump()` |
| `X-Encode` | stdlib `json.dumps` via `JSONResponse` |

The measurement client (`measure.py`) computes network latency as `client_total - server_total`.

## Stack

- **FastAPI** + **Uvicorn** (ASGI)
- **SQLAlchemy 2.0** async + **asyncpg**
- **Pydantic v2** for serialization
- **PostgreSQL 17**

## Endpoints

| Endpoint | Description | Queries |
|---|---|---|
| `GET /api/health` | Returns `{"status": "ok"}`. Pure framework overhead. | 0 |
| `GET /api/books/{id}` | Single book with author details | 4 |
| `GET /api/books?page=1&per_page=100` | 100 books with full details (optimized) | 5 |
| `GET /api/books/n-plus-one?page=1&per_page=100` | Same data, N+1 bug | 302 |

## Run Locally

```bash
# Start Postgres (e.g., via Docker)
docker run -d --name pg -p 5432:5432 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=bench_classic postgres:17

# Install dependencies
uv sync

# Seed the database
uv run seed.py

# Start the server
uv run uvicorn app:app --app-dir src --host 0.0.0.0 --port 8080

# Run measurements
uv run measure.py --base-url http://localhost:8080 --output results.json
```

## Deploy to Fly.io

```bash
fly apps create api-lifecycle-bench
fly postgres create --name api-lifecycle-db --region ams
fly postgres attach api-lifecycle-db --app api-lifecycle-bench
fly deploy
fly ssh console -C "python seed.py"
```

## Measure Against Deployed App

```bash
uv run measure.py --base-url https://api-lifecycle-bench.fly.dev --output results.json
```

## Data

- `seed_data.json` — 4,215 real books from Open Library (477 publishers, ~2,800 authors)
- `results.json` — Measurement results (200 samples per endpoint, Turkey → Amsterdam)

## Project Structure

```
src/
  app.py        — FastAPI app, ORM models, Pydantic schemas, routes
  database.py   — Engine, sessions, cursor event timing, contextvars
  middleware.py  — ASGI middleware computing total server time + framework overhead
measure.py      — Client measurement script (reads timing headers)
seed.py         — Database seeder (reads seed_data.json)
```
