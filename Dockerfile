FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ATLAS_DATABASE_PATH=/data/atlas.db

WORKDIR /app

RUN groupadd --system --gid 10001 atlas \
    && useradd --system --uid 10001 --gid atlas --home-dir /app atlas \
    && mkdir -p /data \
    && chown atlas:atlas /data

COPY pyproject.toml ./
COPY src ./src

RUN pip install --no-cache-dir .

USER atlas

EXPOSE 8000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]

CMD ["uvicorn", "atlas.main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000"]
