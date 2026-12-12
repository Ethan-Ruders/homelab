FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "fastapi>=0.115,<1" "uvicorn>=0.32,<1" "httpx>=0.27,<1" "pyyaml>=6,<7" \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin dash
# Base pays/IP DB-IP Lite (CC BY 4.0, https://db-ip.com), embarquée à la construction :
# le tableau de bord ne fait aucune requête extérieure pour localiser les IP bannies.
RUN mkdir -p /app/geoip && python -c "import datetime,urllib.request; \
m=datetime.date.today().strftime('%Y-%m'); \
r=urllib.request.Request(f'https://download.db-ip.com/free/dbip-country-lite-{m}.csv.gz',headers={'User-Agent':'homelab-dashboard'}); \
open('/app/geoip/dbip-country-lite.csv.gz','wb').write(urllib.request.urlopen(r,timeout=60).read())" \
 || echo "GeoIP indisponible : les pays des IP bannies ne seront pas affichés"
WORKDIR /app
COPY app/ /app/
COPY tests/ /app/tests/
USER dash
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=2)"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "172.22.0.16"]
