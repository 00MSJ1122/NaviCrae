FROM python:3.12.13-slim@sha256:229a2c5bfa27522db7815ea81f9bed70af17ccb9de9fc7ad142b1877b5830d36
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/app/.venv UV_CACHE_DIR=/tmp/uv-cache PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.11.28
COPY pyproject.toml uv.lock uv.toml ./
COPY src ./src
COPY assets ./assets
COPY fixtures ./fixtures
COPY evals ./evals
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --locked --no-dev && useradd --uid 10001 --create-home app && mkdir -p /app/var/private && chown -R app:app /app
USER app
EXPOSE 8000
CMD ["/app/.venv/bin/uvicorn", "commerce_hub.entrypoints.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
