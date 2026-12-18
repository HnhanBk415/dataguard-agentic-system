FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATAGUARD_DB_PATH=/app/var/dataguard.sqlite \
    DATAGUARD_DATASETS_DIR=/app/datasets \
    DATAGUARD_LLM_PROVIDER=fixed

COPY backend /app/backend
COPY datasets /app/datasets

RUN pip install --no-cache-dir -e "/app/backend[dev]"

EXPOSE 8000

CMD ["sh", "-c", "python -m dataguard.cli seed && uvicorn dataguard.api.app:create_app --factory --host 0.0.0.0 --port 8000"]
