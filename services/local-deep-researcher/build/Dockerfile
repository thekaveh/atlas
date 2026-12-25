ARG BASE_IMAGE=${LOCAL_DEEP_RESEARCHER_IMAGE:-python:3.11.15-slim}
FROM ${BASE_IMAGE}

# Set working directory
WORKDIR /app

# Install system dependencies (LDR is DB-free — no postgresql-client/psql).
# The pinned base lags Debian security updates, so the final-image gate sees
# fixable findings the pin alone cannot clear. Take the published updates the
# same way services/spark and services/airflow do; this trades byte-for-byte
# base reproducibility for a patched runtime.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install uv for faster Python package management (pinned so the dependency
# installer itself is deterministic across rebuilds). uv stays in the image
# because the entrypoint builds the runtime venv with it on first launch;
# 0.13.4 is the first release whose bundled CA store leaves out the distrusted
# emSign ECC Root CA - G3 (GHSA-hq85-5cpj-mr62). It also links the fixed
# quinn-proto (GHSA-4w2j-m93h-cj5j, #1002).
#
# The base's system setuptools (79.0.1) vendors jaraco.context 5.3.0 and
# wheel 0.45.1 with fixed HIGH findings, and nothing here uses it: the
# runtime venv gets its own lock-pinned setuptools/wheel from
# config/runtime-requirements.lock, and the init scripts import neither.
# Drop it, which also matches the python:3.12-slim images that ship none.
# pip 26.3 vendors certifi 2026.10.23, which excludes the distrusted emSign
# ECC Root CA - G3. The base pip still vendors it, so upgrade before first use (#1905).
RUN pip install --no-cache-dir pip==26.3
RUN pip install --no-cache-dir uv==0.13.4 \
    && pip uninstall --yes setuptools

# Create necessary directories
RUN mkdir -p /app/data /app/config /app/repo

# Copy initialization scripts
COPY scripts/ /app/scripts/
COPY config/ /app/config/

# Make scripts executable
RUN chmod +x /app/scripts/*.sh /app/scripts/*.py

# Create healthcheck script
RUN echo '#!/bin/bash\ncurl -f http://localhost:2024/docs || exit 1' > /app/scripts/healthcheck.sh && \
    chmod +x /app/scripts/healthcheck.sh

# Set environment variables
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

# Expose port
EXPOSE 2024

# Health check
# start-period bumped to 300s because the entrypoint clones the upstream
# LDR repo + `uv pip install` ~72 packages (numpy, lxml, langchain,
# langgraph, openai, tiktoken, …) on first launch. On a clean machine
# this routinely takes 2-5 minutes over the network; 60s flipped the
# container to ``unhealthy`` long before the langgraph server bound to
# :2024. Subsequent restarts hit the cached venv and pass in <10s, so
# the higher ceiling costs nothing in steady state.
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 \
    CMD /app/scripts/healthcheck.sh

# Run initialization and start the service
CMD ["/app/scripts/docker-entrypoint.sh"]
