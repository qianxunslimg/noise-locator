FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 NOISE_LOCATOR_DATA_DIR=/data
WORKDIR /app
COPY server/requirements*.txt /app/server/
RUN pip install --no-cache-dir -r server/requirements.txt \
    && useradd --create-home --uid 10001 noise \
    && mkdir /data && chown noise:noise /data

FROM base AS development
RUN apt-get update && apt-get install -y --no-install-recommends g++ nodejs \
    && rm -rf /var/lib/apt/lists/*
COPY requirements-dev.txt /app/
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY server/ /app/server/
COPY desktop/recorder.py /app/desktop/recorder.py
COPY tests/ /app/tests/
COPY firmware/include/ /app/firmware/include/
COPY scripts/ /app/scripts/
USER noise
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8765", "--reload", "--reload-dir", "/app/server"]

FROM base AS runtime
COPY server/ /app/server/
USER noise
EXPOSE 8765
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=2)"
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8765"]
