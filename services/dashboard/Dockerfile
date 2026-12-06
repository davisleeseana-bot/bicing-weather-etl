# Base image: a small official Python image
FROM python:3.12-slim

# Don't write .pyc files; print logs immediately (no buffering)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Work inside /app in the container
WORKDIR /app

# Install Python libraries first (Docker caches this step)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# API code and the static front end
COPY app/ ./app/
COPY static/ ./static/

EXPOSE 8000

# Start the web server (FastAPI app object in app/main.py)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
