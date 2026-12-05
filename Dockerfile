FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8080
WORKDIR /app
RUN groupadd --gid 10001 observatory && useradd --uid 10001 --gid 10001 --no-create-home observatory && install -d -o observatory -g observatory /data
COPY server.py monitor.py chain.py keys.py ./
COPY data/registry.json.gz data/
COPY public/ public/
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).read()"
CMD ["python","server.py"]
