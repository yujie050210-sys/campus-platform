# ---------- Frontend ----------
FROM node:22-alpine AS frontend
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---------- Runtime ----------
FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PIP_NO_CACHE_DIR=1 \
    FRONTEND_DIST=/app/frontend/dist \
    FILE_STORAGE_ROOT=/data/files \
    EVAL_EXPORT_DIR=/data/eval
WORKDIR /app/backend
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --only-binary=:all: -r /app/backend/requirements.txt
RUN useradd -m -u 10001 app \
    && mkdir -p /data/files /data/eval \
    && chown -R app:app /data /app \
    && chmod 700 /data/eval
COPY --chown=app:app backend/ /app/backend/
COPY --chown=app:app --from=frontend /fe/dist /app/frontend/dist
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
