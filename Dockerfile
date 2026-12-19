# SendPic — 컨테이너 배포 (VM에 직접 설치하려면 install.sh 사용)
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SENDPIC_DATA=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY static ./static
RUN useradd --system --uid 10001 sendpic && mkdir -p /data && chown sendpic /data
USER sendpic
VOLUME ["/data"]
EXPOSE 8095
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8095/healthz')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8095", "--loop", "uvloop", "--http", "httptools", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-keep-alive", "75"]
