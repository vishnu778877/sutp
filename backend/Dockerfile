FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1
# alembic/env.py imports the app package, so /app must be on the import path for "alembic upgrade head"
ENV PYTHONPATH=/app
