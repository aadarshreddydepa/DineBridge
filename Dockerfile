FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Bill PDFs (api/billing/document.py): WeasyPrint lays text out with Pango and HarfBuzz. The fonts
# themselves are files in api/billing/fonts, not packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fontconfig \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 app

COPY --chown=app:app manage.py /app/manage.py
COPY --chown=app:app api /app/api
COPY --chown=app:app dinebridge /app/dinebridge
COPY --chown=app:app db/migrations /app/db/migrations
COPY --chown=app:app db/migrate.py /app/db/migrate.py
COPY --chown=app:app db/set_app_password.py /app/db/set_app_password.py
RUN mkdir -p /app/uploads && chown app:app /app/uploads

USER app
EXPOSE 8000
CMD ["sh", "-c", "exec gunicorn dinebridge.asgi:application -k uvicorn_worker.UvicornWorker --workers ${WEB_CONCURRENCY:-3} --bind 0.0.0.0:${PORT:-8000}"]
