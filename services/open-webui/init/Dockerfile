# Init-container exception to the stack's "vanilla alpine + apk add" rule:
# this init needs psycopg2-binary + PyJWT, both of which ship glibc-only
# wheels (musl/alpine incompatible). Python-slim avoids the apk + build-deps
# gymnastics. Override via OPEN_WEB_UI_INIT_IMAGE in .env if needed.
#
# Pin matches the reviewed Python base used by litellm/init. The
# previous default was `python:3.12-slim` — a floating patch tag that
# silently rolled forward, leaving the two
# init containers out of step (litellm/init explicitly pinned 3.12.7
# for the same reproducibility reason). psycopg2-binary 2.9.9 ships
# cp312 wheels so the original 3.11 pin was no longer load-bearing.
ARG BASE_IMAGE=python:3.12.14-slim-bookworm@sha256:0f5b26b9518d002b6173fd61daad821fa340635ebfec5bba471013f9ca114579
FROM ${BASE_IMAGE}

# Debian security fixes normally arrive through a reviewed BASE_IMAGE refresh.
# When the newest published base still carries fixed findings (2026-09-18: the
# current python:3.12.14-slim-bookworm index still ships libpcre2 10.42-1 with
# three fixed HIGH advisories, #1002), take the published updates the same way
# services/backend, services/jupyterhub and services/neo4j do. This trades
# byte-for-byte base reproducibility for a patched runtime; the final-image
# scan still gates every refresh.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONUNBUFFERED=1

# Exact pins mirror the repository-owned, vulnerability-audited shared init
# closure in services/requirements-init-locked.txt. The build context is this
# service directory, so the repository gate verifies these inline pins against
# that central lock instead of copying a file from outside the context.
# pip 26.3 vendors certifi 2026.10.23, which excludes the distrusted emSign
# ECC Root CA - G3. The base pip still vendors it, so upgrade before first use (#1905).
RUN pip install --no-cache-dir pip==26.3
RUN pip install --no-cache-dir \
    certifi==2026.10.19 \
    charset-normalizer==3.5.1 \
    idna==3.19 \
    psycopg2-binary==2.9.9 \
    PyJWT==2.15.1 \
    requests==2.33.0 \
    urllib3==2.8.0

COPY scripts/ /app/scripts/
RUN chmod +x /app/scripts/*.py

CMD ["sh", "-c", "python3 /app/scripts/register-tools.py && python3 /app/scripts/register-functions.py && python3 /app/scripts/configure-image-generation.py"]
