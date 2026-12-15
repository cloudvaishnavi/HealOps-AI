# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Install main backend and intelligence service dependencies in isolated virtualenvs
# to preserve exact version pins (e.g., httpx <0.29 vs 0.29.0 and pinned ML libraries).
COPY requirements.txt /app/requirements.txt
COPY intelligence_service/HealOps_Unified_Intelligence/requirements.txt /app/intelligence_service/HealOps_Unified_Intelligence/requirements.txt

RUN python -m venv /opt/backend-venv \
    && /opt/backend-venv/bin/pip install --upgrade pip \
    && /opt/backend-venv/bin/pip install -r /app/requirements.txt \
    && /opt/backend-venv/bin/pip check

RUN python -m venv /opt/intelligence-venv \
    && /opt/intelligence-venv/bin/pip install --upgrade pip \
    && /opt/intelligence-venv/bin/pip install -r /app/intelligence_service/HealOps_Unified_Intelligence/requirements.txt \
    && /opt/intelligence-venv/bin/pip check

COPY backend /app/backend
COPY healops_agent /app/healops_agent
COPY intelligence_service /app/intelligence_service
COPY start.sh /app/start.sh

RUN sed -i 's/\r$//' /app/start.sh \
    && chmod +x /app/start.sh \
    && mkdir -p /app/intelligence_service/HealOps_Unified_Intelligence/configs/calibrations \
    && useradd --create-home --shell /bin/bash healops \
    && chown -R healops:healops /app /opt/backend-venv /opt/intelligence-venv

USER healops

EXPOSE 10000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD /opt/backend-venv/bin/python -c "import os, urllib.request; p = os.getenv('PORT', '10000'); urllib.request.urlopen(f'http://127.0.0.1:{p}/health/live', timeout=3).read()" || exit 1

CMD ["/app/start.sh"]
