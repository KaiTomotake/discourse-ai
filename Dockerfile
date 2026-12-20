FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/discourse-ai.db \
    LISTEN_HOST=0.0.0.0 \
    LISTEN_PORT=8080

RUN useradd --system --create-home --uid 10001 app \
 && mkdir -p /data && chown app:app /data

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

USER app
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD python -c "import os,ssl,urllib.request; tls=bool(os.environ.get('TLS_CERT_FILE')); urllib.request.urlopen('%s://127.0.0.1:%s/healthz' % ('https' if tls else 'http', os.environ.get('LISTEN_PORT','8080')), timeout=3, context=ssl._create_unverified_context() if tls else None)" || exit 1

CMD ["python", "-m", "discourse_ai"]
