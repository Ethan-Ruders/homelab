FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "fastapi>=0.115,<1" "uvicorn>=0.32,<1" "httpx>=0.27,<1" "pyyaml>=6,<7" \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin dash
WORKDIR /app
COPY app/ /app/
USER dash
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=2)"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "172.22.0.16"]
