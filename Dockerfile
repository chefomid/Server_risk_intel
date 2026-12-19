FROM python:3.12-slim-bookworm

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml requirements.txt ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

ENV RISK_INTEL_HOST=0.0.0.0
ENV RISK_INTEL_PORT=8080
ENV RISK_INTEL_MEMORY=1280MB
ENV RISK_INTEL_THREADS=2

EXPOSE 8080

# Mount volumes at /app/data and /app/warehouse in production.
CMD ["python", "-m", "risk_intel", "serve"]