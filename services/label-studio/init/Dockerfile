ARG BASE_IMAGE=alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
FROM ${BASE_IMAGE}

# The pinned Alpine base lags its published updates, so the final-image scan sees
# fixable findings the pin cannot clear (#1002). Same pattern as services/backup.
RUN apk upgrade --no-cache \
    && apk add --no-cache postgresql-client

ENTRYPOINT ["/bin/sh"]
