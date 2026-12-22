FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 LEADENGINE_SECRETS_DIR=/run/leadengine HEADLESS=0 EMBEDDINGS=off
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Railway mounts the volume on /app/data. It holds the database, so a restart loses nothing.
CMD ["python", "-m", "leadengine", "host"]
