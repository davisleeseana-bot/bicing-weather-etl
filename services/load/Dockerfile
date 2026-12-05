# Built from the repository root (see docker-compose.yml) so the image can include
# db/migrations: Airflow starts this container with only /data mounted.

# Base image: a small official Python image
FROM python:3.12-slim

# Don't write .pyc files; print logs immediately (no buffering)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MIGRATIONS_DIR=/migrations

# Work inside /app in the container
WORKDIR /app

# Install Python libraries first (Docker caches this step)
COPY services/load/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# SQL migrations (numbered 001_..., 002_..., applied in order)
COPY db/migrations/ /migrations/

# Copy the script
COPY services/load/load.py .

# Command that runs when the container starts
CMD ["python", "load.py"]
