ARG BASE_IMAGE=nvcr.io/nvidia/pytorch:26.06-py3
FROM ${BASE_IMAGE}

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# The emSign ECC Root CA - G3 root is distrusted (GHSA-6q48-6c7w-9gw2, #1905).
# Newer ca-certificates already disable it. Disable it here for older ones, and
# fail the build if it stays enabled (#2111).
RUN if grep -q '^mozilla/emSign_ECC_Root_CA_-_G3.crt$' /etc/ca-certificates.conf; then \
      sed -i 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt$|!mozilla/emSign_ECC_Root_CA_-_G3.crt|' /etc/ca-certificates.conf; \
    fi \
    && update-ca-certificates --fresh \
    && ! grep -q '^mozilla/emSign_ECC_Root_CA_-_G3.crt$' /etc/ca-certificates.conf

# Copy requirements
COPY gpu/requirements.txt /app/requirements.txt
COPY gpu/requirements-locked.txt /app/requirements-locked.txt

# Install Python dependencies
# pip 26.3 vendors certifi 2026.10.23, which excludes the distrusted emSign
# ECC Root CA - G3. The base pip still vendors it, so upgrade before first use (#1905).
RUN pip install --no-cache-dir pip==26.3
RUN pip install --no-cache-dir \
      -r requirements.txt -c requirements-locked.txt

# Copy shared API server and provider modules
COPY shared/api_server.py /app/
COPY bounded_upload.py /app/
COPY provider_boundary.py /app/
COPY startup.py /app/
COPY transcription_api.py /app/

# Copy GPU-specific transcription logic
COPY gpu/transcribe.py /app/

# Create cache directory
RUN mkdir -p /root/.cache/huggingface

# Expose port
EXPOSE 8000

# The healthcheck is defined only in compose.yml (start_period 810s covers the
# model load). Compose overrides any image HEALTHCHECK, so a copy here drifted
# from it (120s here, 810s there).

# Run server
CMD ["python", "-m", "uvicorn", "api_server:app", "--host", "0.0.0.0", "--port", "8000"]
