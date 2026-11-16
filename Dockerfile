FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    libzbar0 ghostscript ffmpeg libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
ENV PPI_DATA_DIR=/data \
    PORT=8000 \
    WEB_CONCURRENCY=1 \
    FORWARDED_ALLOW_IPS=*
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health',timeout=4)" || exit 1
# Shell form so $PORT (set by Render / Railway / Fly) is honoured.
# One worker by default: the login rate limiter is per process and the first-run admin seed
# must not race on SQLite. Raise WEB_CONCURRENCY only when DATABASE_URL points at PostgreSQL.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY} \
    --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS}"
