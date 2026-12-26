#!/bin/sh
# The per-service databases that services/supabase/db/scripts/05-scoped-roles.sh
# creates beside SUPABASE_DB_NAME. backup-all.sh and restore-postgres.sh source
# this list, so both handle the same set. test_service_database_backup.py fails
# when that script creates a database that is missing here.
# shellcheck disable=SC2034 # read by the scripts that source this file
SERVICE_DATABASES="litellm airflow langfuse trueforge mlflow label_studio iceberg supavisor"

# Prints the live database name for one entry of SERVICE_DATABASES.
service_database_name() {
  case "$1" in
    litellm) service_database=${LITELLM_DB_NAME:-litellm} ;;
    langfuse) service_database=${LANGFUSE_DB_NAME:-langfuse} ;;
    trueforge) service_database=${TRUEFORGE_DB_NAME:-trueforge} ;;
    mlflow) service_database=${MLFLOW_DB_NAME:-mlflow} ;;
    label_studio) service_database=${LABEL_STUDIO_DB_NAME:-label_studio} ;;
    airflow|iceberg|supavisor) service_database=$1 ;;
    *) echo "service databases: unknown entry: $1" >&2; return 64 ;;
  esac
  # libpq reads a name with '=' or a URI scheme as a connection string.
  case "$service_database" in
    *=*|postgres://*|postgresql://*)
      echo "service databases: $1 needs a literal database name" >&2; return 64 ;;
  esac
  printf '%s' "$service_database"
}
