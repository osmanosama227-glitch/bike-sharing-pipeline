FROM python:3.12-slim

# Logs appear immediately in `docker compose logs`; no .pyc files in the image
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependencies first, so this layer is cached until requirements.txt changes
COPY requirements.txt .
RUN pip install --no-cache-dir --default-timeout=300 --retries 10 -r requirements.txt
# Only the code, SQL and the fallback dataset are copied. Secrets come
# from environment variables, data from a mounted volume.
# data/raw/hour.csv is copied in so Kestra script tasks still have the
# local fallback even when ./data is not mounted into their container.
COPY scripts/ ./scripts/
COPY sql/ ./sql/
COPY data/raw/hour.csv ./data/raw/hour.csv

CMD ["python", "-m", "scripts.ingest"]
