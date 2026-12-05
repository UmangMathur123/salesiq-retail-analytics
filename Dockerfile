# Multi-stage production Dockerfile (Frontend + Backend in one container for Render / Railway / Cloud Run)
FROM node:22-alpine AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim AS runtime
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY backend ./backend
COPY scripts ./scripts
COPY --from=frontend-build /app/frontend/dist ./frontend/dist

RUN pip install --no-cache-dir -e . \
    && mkdir -p /app/data/raw /app/data/processed /app/data/artifacts /app/data/uploads /app/mlruns

ENV PYTHONPATH=/app/backend \
    APP_ENV=production \
    FRONTEND_DIST_DIR=/app/frontend/dist \
    AUTO_SEED_USERS=true \
    ALLOW_PRIVATE_DB_HOSTS=false \
    PORT=8000

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
