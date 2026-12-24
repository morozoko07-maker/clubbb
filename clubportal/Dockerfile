FROM python:3.13-slim
RUN useradd --system --uid 10001 --home /data clubbb && mkdir /data && chown clubbb /data
WORKDIR /app
COPY app.py seed.py seed.json ./
COPY static ./static
ENV HOST=0.0.0.0 PORT=8770 PORTAL_DB=/data/portal.db PORTAL_DATA=/data PYTHONDONTWRITEBYTECODE=1
USER clubbb
EXPOSE 8770
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD ["python3", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8770/healthz', timeout=4)"]
CMD ["python3", "app.py"]
