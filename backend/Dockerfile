# ---- Builder stage: install Python dependencies into an isolated venv ----
FROM python:3.12-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage: lean image with GeoDjango runtime libs & non-root user ----
FROM python:3.12-slim

# gdal-bin pulls in the matching libgdal/libgeos/libproj runtime libraries for GeoDjango;
# binutils lets ctypes.util.find_library locate them; gosu drops root after volume prep.
RUN apt-get update && apt-get install -y --no-install-recommends \
    binutils \
    gdal-bin \
    gosu \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app . .

RUN chown app:app /app && chmod +x /app/docker-entrypoint.sh

# Collect Django Admin static assets (served by WhiteNoise) as the non-root user.
RUN gosu app env DJANGO_DEBUG=False DJANGO_SECRET_KEY=collectstatic-build-only \
    python manage.py collectstatic --noinput

EXPOSE 8000

ENTRYPOINT ["/app/docker-entrypoint.sh"]

# Production server. Migrations run as a separate release step (see fly.toml);
# docker-compose overrides this with migrate + seed_demo + runserver for local dev.
CMD ["gunicorn", "locus_backend.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120", "--access-logfile", "-"]
