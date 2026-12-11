FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
# Cloud Run inyecta PORT. Sin access log: Cloud Run ya registra cada petición.
CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --no-access-log
