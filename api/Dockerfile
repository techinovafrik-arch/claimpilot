# Image de production de l'API ClaimPilot.
#   docker build -t claimpilot-api api/
# Au démarrage : migrations (alembic upgrade head) puis uvicorn.
# Toute la configuration passe par l'environnement (CLAIMPILOT_*), jamais par l'image.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

RUN pip install --no-cache-dir uv
WORKDIR /app

# Dépendances d'abord (couche mise en cache tant que le lockfile ne change pas).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 claimpilot \
    && mkdir -p /data/storage && chown claimpilot /data/storage
USER claimpilot

ENV PATH="/app/.venv/bin:$PATH" \
    CLAIMPILOT_STORAGE_DIR=/data/storage
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn claimpilot.main:create_app --factory --host 0.0.0.0 --port 8000"]
