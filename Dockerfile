FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY src ./src

# Sync job runs once and exits; state lives in the Gemini File Search store,
# the manifest mirror is written to /app/data (mount a volume to persist it).
ENTRYPOINT ["python", "main.py"]
