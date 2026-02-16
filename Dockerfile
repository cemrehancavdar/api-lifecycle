FROM python:3.13-slim

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml .
RUN uv pip install --system --no-cache -r pyproject.toml

COPY src/ ./src/
COPY seed.py seed_data.json ./

EXPOSE 8080

CMD ["python", "-m", "uvicorn", "app:app", \
     "--app-dir", "src", \
     "--host", "0.0.0.0", "--port", "8080", \
     "--log-level", "warning", "--no-access-log"]
