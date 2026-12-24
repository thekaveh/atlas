ARG BASE_IMAGE=alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
FROM ${BASE_IMAGE}

# The pinned Alpine base lags its published updates, so the final-image scan sees
# fixable findings the pin cannot clear (#1002). Same pattern as services/backup.
RUN apk upgrade --no-cache \
    && apk add --no-cache \
    bash=5.3.9-r1 \
    ca-certificates=20261020-r0 \
    curl=8.23.0-r0 \
    jq=1.8.2-r0 \
    postgresql17-client=17.12-r0 \
    python3=3.14.11-r0
