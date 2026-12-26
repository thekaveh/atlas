# Fallback mirrors BACKEND_IMAGE in service.yml — compose overrides via
# build.args; CI build-validation builds with this default, so keep in sync.
ARG BASE_IMAGE=${BACKEND_IMAGE:-python:3.12.14-bookworm@sha256:581429e3df12d76e6af4be5ab7d0e7fc2013eb57dc23d2de691411c8efdbb970}

# Empty by default. BACKEND_CODE_MODE=image replaces this stage with the
# consumer's plugin root, passed as the named build context `plugins` (#1042).
FROM scratch AS plugins

FROM ${BASE_IMAGE} AS runtime

WORKDIR /app

# Debian security fixes normally arrive through a reviewed BASE_IMAGE refresh.
# When the newest published base still carries fixed findings (2026-09-17: the
# current python:3.12.14-bookworm index itself reports 87 fixed HIGH advisories,
# 64 of them in linux-libc-dev, #1002), take the published updates the same way
# services/airflow, services/spark, services/asset-baker, services/asset-worker
# and services/backup do. This trades byte-for-byte base reproducibility for a
# patched runtime; the final-image scan still gates every refresh.
# The emSign ECC Root CA - G3 root is distrusted (GHSA-6q48-6c7w-9gw2, #1905).
# Newer ca-certificates releases already disable it (`!mozilla/...`). An older
# base still enables it, so disable it here too. Either way the line must end
# up disabled, and the bundle is rebuilt from the config (#1905).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && if grep -q '^mozilla/emSign_ECC_Root_CA_-_G3.crt$' /etc/ca-certificates.conf; then \
         sed -i 's|^mozilla/emSign_ECC_Root_CA_-_G3.crt$|!mozilla/emSign_ECC_Root_CA_-_G3.crt|' /etc/ca-certificates.conf; \
       fi \
    && grep -q '^!mozilla/emSign_ECC_Root_CA_-_G3.crt$' /etc/ca-certificates.conf \
    && update-ca-certificates --fresh \
    && rm -rf /var/lib/apt/lists/*

# `full` installs every optional pack. `core` leaves out Ray, Ragas, transformers
# and scikit-learn (#1041). Declared here so both variants share the layers above.
ARG BACKEND_PACKS=full

# Copy requirements first for better layer caching
COPY ./app/requirements.txt ./app/requirements-locked.txt \
     ./app/requirements-core.txt ./app/requirements-core-locked.txt ./

# Install dependencies with a deterministic uv version, then remove the build
# installer so its Rust dependency graph is not shipped in the runtime image.
# The Ray wheel also ships ray/jars (ray_dist.jar) for Java workers. The Backend
# reaches Ray only through its REST job-submission API (app/ray_client.py) and
# this image has no JVM, so the jar can never run; it carried jackson-databind
# 2.18.6 (CVE-2026-68497, #1308). Deleting it in the install layer keeps it out
# of every image layer, and `test -d` fails the build if Ray moves it.
# Ray also bundles aiohttp 3.14.1 for its runtime-env agent, which the Backend
# never starts. Trivy flags that copy (CVE-2026-111064, #1948). Removing it
# leaves the Backend's own aiohttp 3.14.4 in place; `test -d` fails the build
# if Ray moves or renames the bundle.
# pip 26.3 vendors certifi 2026.10.23, which excludes the G3 root. The base's
# pip 25.0.1 still vendors G3, and the plugin seam runs pip at startup (#1905).
RUN pip install --no-cache-dir pip==26.3 uv==0.11.19 && \
    if [ "${BACKEND_PACKS}" = core ]; then \
      cp requirements-core.txt requirements.txt && \
      cp requirements-core-locked.txt requirements-locked.txt; \
    elif [ "${BACKEND_PACKS}" != full ]; then \
      echo "BACKEND_PACKS must be full or core" >&2; exit 1; \
    fi && \
    uv pip install --system --no-cache-dir \
      -r requirements.txt -c requirements-locked.txt && \
    pip uninstall --yes uv && \
    if [ "${BACKEND_PACKS}" = full ]; then \
      ray_jars="$(python -c 'import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec("ray").origin).parent / "jars")')" && \
      test -d "$ray_jars" && \
      rm -rf "$ray_jars" && \
      ray_agent="$(python -c 'import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec("ray").origin).parent / "_private/runtime_env/agent/thirdparty_files")')" && \
      test -d "$ray_agent/aiohttp-3.14.1.dist-info" && \
      rm -rf "$ray_agent/aiohttp" "$ray_agent/aiohttp-3.14.1.dist-info"; \
    fi

# Copy application code
COPY ./app .

# Fail the build if the installed packs do not match the variant. No bytecode is
# written, so the check adds nothing to the image.
RUN if [ "${BACKEND_PACKS}" = core ]; then expected="--forbid"; else expected="--require"; fi && \
    HOME=/tmp/pack-smoke PYTHONDONTWRITEBYTECODE=1 python -m pack_smoke "$expected" ray,eval,ml && \
    rm -rf /tmp/pack-smoke

# Copy configuration script
COPY ./configure-backend.sh /usr/local/bin/configure-backend.sh

# Create a non-root user with a writable home. Runtime dependencies such as
# Chonkie/tokie download tokenizer metadata into the user cache.
RUN groupadd --system --gid 1001 appgroup && \
    useradd --system --create-home --home-dir /home/appuser \
      --uid 1001 --gid appgroup appuser && \
    chmod +x /usr/local/bin/configure-backend.sh

# Build revision reported by the authenticated GET /version (#2289). Declared
# after the dependency and user layers so a new revision rebuilds only this.
ARG ATLAS_REVISION=unknown
ENV HOME=/home/appuser \
    XDG_CACHE_HOME=/home/appuser/.cache \
    ATLAS_BUILD_REVISION=${ATLAS_REVISION}

# Switch to the non-root user
USER appuser

# Health check (using httpx which is already a dependency)
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
  CMD python -c "import httpx; httpx.get('http://localhost:8000/ready').raise_for_status()"

# Expose API port
EXPOSE 8000

# Run the application with dynamic configuration.
# The dev auto-reloader is OPT-IN (#679): the production/consumer image runs
# plain uvicorn so host-side git churn in a bind-mounted plugin dir cannot
# restart or crash-loop the backend. configure-backend.sh appends --reload only
# when BACKEND_DEV_RELOAD=true (uvicorn[standard] brings watchfiles). Consumers
# editing plugins live can opt in; the plugin seam installs at boot, so a
# container recreate — not a hot reload — is the correct pickup path.
ENTRYPOINT ["/usr/local/bin/configure-backend.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

# BACKEND_CODE_MODE=image: the plugin root and its requirements are part of the
# image, so startup runs no pip. The Backend lock constrains the plugins; a
# conflicting pin fails the build. The lock file lists what was installed.
FROM runtime AS with-plugins
USER root
COPY --from=plugins / /opt/atlas-plugins/
RUN for file in /opt/atlas-plugins/requirements.txt /opt/atlas-plugins/*/requirements.txt; do \
      if [ -f "$file" ]; then echo "-r $file" >> /tmp/plugin-requirements.txt; fi; \
    done && \
    if [ -f /tmp/plugin-requirements.txt ]; then \
      pip install --no-cache-dir uv==0.11.19 && \
      uv pip install --system --no-cache-dir \
        -r /tmp/plugin-requirements.txt -c requirements-locked.txt && \
      pip uninstall --yes uv && \
      rm /tmp/plugin-requirements.txt; \
    fi && \
    chmod -R a+rX /opt/atlas-plugins && \
    pip freeze --all > /opt/atlas-plugins.lock
ENV BACKEND_CODE_MODE=image
USER appuser

# The default target: the image without plugins.
FROM runtime
