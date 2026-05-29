FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps kept minimal — pyarrow / duckdb / matplotlib ship wheels.
RUN apt-get update && apt-get install -y --no-install-recommends \
      tini \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps first for layer caching.
COPY pyproject.toml ./
RUN mkdir -p src/replay && touch src/replay/__init__.py \
    && pip install -e .

# Now copy the actual source. In dev, docker-compose bind-mounts over /app/src
# so changes don't require a rebuild.
COPY src ./src

ENV REPLAY_DATA_ROOT=/data

EXPOSE 8080

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "replay.web.app:app", "--host", "0.0.0.0", "--port", "8080", "--reload", "--reload-dir", "/app/src"]
