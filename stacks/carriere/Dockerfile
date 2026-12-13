FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Paris

WORKDIR /app

RUN pip install --no-cache-dir \
    fastapi==0.115.6 \
    "uvicorn[standard]==0.32.1" \
    psycopg2-binary==2.9.10 \
    httpx==0.28.1 \
    openpyxl==3.1.5 \
    jinja2==3.1.5 \
    python-multipart==0.0.20 \
    tzdata==2025.2 \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin carriere

COPY --from=common --chown=root:root radar_common/ /app/radar_common/
COPY --chown=root:root app/ /app/app/

USER carriere

EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=8); sys.exit(0 if r.status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
