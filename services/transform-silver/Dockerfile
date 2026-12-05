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

# Copy the script
COPY transform_silver.py .

# Command that runs when the container starts
CMD ["python", "transform_silver.py"]
