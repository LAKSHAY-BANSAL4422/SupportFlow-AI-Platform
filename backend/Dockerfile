FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.lock.txt ./
COPY vendor ./vendor
RUN pip install -r requirements.lock.txt

COPY . .
RUN useradd --create-home --uid 10001 app && mkdir -p /app/uploads && chown -R app /app/uploads
USER app

EXPOSE 8000
# Apply migrations, then serve. Seeding is a separate, explicit step (see docker-compose `seed`).
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
