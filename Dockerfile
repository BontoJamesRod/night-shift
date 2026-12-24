# The public demo: scripted agents only, no API key needed or used.
#   docker build -t nightshift .
#   docker run --rm -p 8017:8017 -e NIGHTSHIFT_HOSTS=localhost nightshift
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 NIGHTSHIFT_PUBLIC=1 NIGHTSHIFT_DATA=/data PORT=8017
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY nightshift nightshift
COPY recordings recordings
COPY results results
RUN useradd --system --uid 10001 nightshift && mkdir /data && chown nightshift /data
USER nightshift
EXPOSE 8017
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://localhost:{os.environ['PORT']}/healthz\", timeout=4)"]
CMD ["python", "-m", "nightshift", "serve"]
