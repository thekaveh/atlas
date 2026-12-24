# Default must match services/docling/service.yml::images and
# services/docling/compose.yml so a hand-invoked `docker buildx build .`
# pulls the same image the bootstrapper-managed compose flow uses.
ARG BASE_IMAGE=pytorch/pytorch:2.13.0-cuda12.6-cudnn9-runtime@sha256:6acf597eeb8e376a96580dde4952f37cc017fef732bb40bfc73f28f25e3f64b4
FROM ${BASE_IMAGE}

WORKDIR /app

# Install system dependencies for Docling
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gcc \
    g++ \
    libgomp1 \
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
RUN pip install --no-cache-dir -r requirements.txt -c requirements-locked.txt \
    && pip check

# Python's default TLS context reads conda's own CA bundle, which the system
# store does not cover. Replace it with certifi's, and fail if G3 remains (#2111).
RUN if [ -f /opt/conda/ssl/cacert.pem ]; then \
      cp "$(python -c 'import certifi; print(certifi.where())')" /opt/conda/ssl/cacert.pem; \
      if grep -q "emSign ECC Root CA - G3" /opt/conda/ssl/cacert.pem; then \
        echo "emSign ECC Root CA - G3 is still in the conda CA bundle" >&2; exit 1; \
      fi; \
    fi

# Copy shared components
COPY shared/*.py /app/
COPY bounded_upload.py /app/
COPY provider_boundary.py /app/
COPY lightrag_bundle.py /app/

# Copy GPU processor
COPY gpu/processor.py /app/

# Create directories
RUN mkdir -p /models /output

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

# Run server
CMD ["python", "-m", "uvicorn", "api_server:app", "--host", "0.0.0.0", "--port", "8000"]
