#!/bin/sh
set -eu

# Expand phase for Atlas database isolation.  The script is intentionally
# idempotent and runs after the schema seed slices on every start, so it covers
# both fresh clusters and upgrades whose objects were created by supabase_admin.

: "${PGHOST:?PGHOST is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"
: "${PGDATABASE:?PGDATABASE is required}"

required_vars='SUPABASE_AUTH_DB_USER SUPABASE_AUTH_DB_PASSWORD
SUPABASE_STORAGE_DB_USER SUPABASE_STORAGE_DB_PASSWORD
SUPABASE_API_DB_USER SUPABASE_API_DB_PASSWORD
SUPABASE_REALTIME_DB_USER SUPABASE_REALTIME_DB_PASSWORD
SUPABASE_META_DB_USER SUPABASE_META_DB_PASSWORD
SUPABASE_STUDIO_DB_USER
POSTGRES_EXPORTER_DB_USER POSTGRES_EXPORTER_DB_PASSWORD
SUPAVISOR_DB_ADMIN_USER SUPAVISOR_DB_ADMIN_PASSWORD
BACKEND_DB_USER BACKEND_DB_PASSWORD
N8N_DB_USER N8N_DB_PASSWORD
OPEN_WEBUI_DB_USER OPEN_WEBUI_DB_PASSWORD
LIGHTRAG_DB_USER LIGHTRAG_DB_PASSWORD
LITELLM_DB_USER LITELLM_DB_PASSWORD LITELLM_DB_NAME
AIRFLOW_DB_USER AIRFLOW_DB_PASSWORD
AIRFLOW_ATLAS_DB_USER AIRFLOW_ATLAS_DB_PASSWORD
LANGFUSE_DB_USER LANGFUSE_DB_PASSWORD LANGFUSE_DB_NAME
TRUEFORGE_DB_USER TRUEFORGE_DB_PASSWORD TRUEFORGE_DB_NAME
MLFLOW_DB_USER MLFLOW_DB_PASSWORD MLFLOW_DB_NAME
LABEL_STUDIO_DB_USER LABEL_STUDIO_DB_PASSWORD LABEL_STUDIO_DB_NAME
ICEBERG_DB_USER ICEBERG_DB_PASSWORD
MCP_POSTGRES_DB_USER MCP_POSTGRES_DB_PASSWORD
JUPYTER_DB_USER JUPYTER_DB_PASSWORD
ZEPPELIN_DB_USER ZEPPELIN_DB_PASSWORD'

for var_name in $required_vars; do
  eval "var_value=\${$var_name-}"
  if [ -z "$var_value" ]; then
    echo "scoped-roles: ERROR - $var_name is required" >&2
    exit 1
  fi
done

configuration_error() {
  echo "scoped-roles: ERROR - invalid database role configuration: $*" >&2
  exit 1
}

validate_identifier_length() {
  identifier_var=$1
  identifier_value=$2
  # Quoted PostgreSQL identifiers are also truncated beyond 63 bytes.
  # Refuse before role changes; preserve spelling within the supported limit.
  identifier_bytes=$(printf '%s' "$identifier_value" | wc -c)
  if [ "$identifier_bytes" -gt 63 ]; then
    configuration_error "$identifier_var exceeds PostgreSQL's limit of 63 bytes"
  fi
}

validate_literal_database_name() {
  database_var=$1
  database_name=$2
  # libpq reinterprets dbname values containing '=' or a PostgreSQL URI as a
  # complete connection string. Reject those spellings so a configurable
  # database name cannot override the separately trusted host/user options.
  case "$database_name" in
    *=*|postgres://*|postgresql://*)
      configuration_error \
        "$database_var must be a literal database name, not libpq connection parameters"
      ;;
  esac
  validate_identifier_length "$database_var" "$database_name"
}

validate_identifier_length PGUSER "$PGUSER"
validate_literal_database_name PGDATABASE "$PGDATABASE"

# Validate the complete resolved identity set before defining or invoking the
# first psql mutation. PostgreSQL permits quoted identifiers with punctuation,
# so this deliberately compares values without imposing a narrower spelling
# policy. It only rejects authority and ownership collisions.
role_vars='SUPABASE_AUTH_DB_USER SUPABASE_STORAGE_DB_USER SUPABASE_API_DB_USER
SUPABASE_REALTIME_DB_USER SUPABASE_META_DB_USER SUPABASE_STUDIO_DB_USER
POSTGRES_EXPORTER_DB_USER
SUPAVISOR_DB_ADMIN_USER BACKEND_DB_USER N8N_DB_USER OPEN_WEBUI_DB_USER
LIGHTRAG_DB_USER LITELLM_DB_USER AIRFLOW_DB_USER AIRFLOW_ATLAS_DB_USER
LANGFUSE_DB_USER TRUEFORGE_DB_USER MLFLOW_DB_USER LABEL_STUDIO_DB_USER ICEBERG_DB_USER
MCP_POSTGRES_DB_USER JUPYTER_DB_USER ZEPPELIN_DB_USER'
checked_role_vars=''
for role_var in $role_vars; do
  eval "role_value=\${$role_var}"
  # shellcheck disable=SC2154 # role_value is assigned by the eval above.
  validate_identifier_length "$role_var" "$role_value"
  upstream_identity=false
  # shellcheck disable=SC2154 # role_value is assigned by the eval above.
  case "$role_var:$role_value" in
    SUPABASE_AUTH_DB_USER:supabase_auth_admin|\
    SUPABASE_STORAGE_DB_USER:supabase_storage_admin|\
    SUPABASE_API_DB_USER:authenticator)
      upstream_identity=true
      ;;
  esac
  if [ "$role_value" = "$PGUSER" ]; then
    configuration_error "$role_var collides with configured admin role '$role_value'"
  fi
  case "$role_value" in
    postgres|supabase_admin|service_role|dashboard_user|anon|authenticated|\
    authenticator|pgbouncer|pg_*|supabase_*)
      if [ "$upstream_identity" != true ]; then
        configuration_error "$role_var collides with reserved/admin role '$role_value'"
      fi
      ;;
  esac
  for checked_var in $checked_role_vars; do
    eval "checked_value=\${$checked_var}"
    # shellcheck disable=SC2154 # checked_value is assigned by the eval above.
    if [ "$role_value" = "$checked_value" ]; then
      configuration_error "$role_var and $checked_var both resolve to role '$role_value'"
    fi
  done
  checked_role_vars="$checked_role_vars $role_var"
done

# These constants are consumed indirectly through database_vars/eval.
# shellcheck disable=SC2034
ATLAS_AIRFLOW_DB_NAME=airflow
# shellcheck disable=SC2034
ATLAS_ICEBERG_DB_NAME=iceberg
# shellcheck disable=SC2034
ATLAS_SUPAVISOR_DB_NAME=supavisor
database_vars='LITELLM_DB_NAME ATLAS_AIRFLOW_DB_NAME LANGFUSE_DB_NAME
TRUEFORGE_DB_NAME MLFLOW_DB_NAME LABEL_STUDIO_DB_NAME ATLAS_ICEBERG_DB_NAME ATLAS_SUPAVISOR_DB_NAME'
checked_database_vars=''
for database_var in $database_vars; do
  eval "database_value=\${$database_var}"
  # shellcheck disable=SC2154 # database_value is assigned by the eval above.
  validate_literal_database_name "$database_var" "$database_value"
  case "$database_value" in
    postgres|template0|template1)
      configuration_error "$database_var collides with primary/reserved database '$database_value'"
      ;;
  esac
  if [ "$database_value" = "$PGDATABASE" ]; then
    configuration_error "$database_var collides with primary database '$database_value'"
  fi
  for checked_var in $checked_database_vars; do
    eval "checked_value=\${$checked_var}"
    if [ "$database_value" = "$checked_value" ]; then
      configuration_error "$database_var and $checked_var both resolve to database '$database_value'"
    fi
  done
  checked_database_vars="$checked_database_vars $database_var"
done

if ! command -v sha256sum >/dev/null 2>&1; then
  configuration_error "sha256sum is required to compare managed password inputs"
fi

psql_admin() {
  target_database=${1:-$PGDATABASE}
  shift
  psql -X -v ON_ERROR_STOP=1 --host "$PGHOST" --username "$PGUSER" \
    --dbname "$target_database" "$@"
}

ensure_login() {
  role_name=$1
  role_password=$2
  # The admin password acts as a private pepper and the role name as domain
  # separation.  rolconfig is visible to other database users, so never store
  # a directly brute-forceable hash of the scoped password there.
  password_fingerprint=$(
    printf '%s\n%s\n%s' "$PGPASSWORD" "$role_name" "$role_password" | sha256sum
  )
  password_fingerprint=${password_fingerprint%% *}
  # The password reaches psql through its environment (\getenv, psql 15+),
  # not `-v password=...`, which exposed every scoped password in the argv.
  ATLAS_SCOPED_ROLE_PASSWORD=$role_password
  export ATLAS_SCOPED_ROLE_PASSWORD
  # The image ships log_statement=ddl, which would write the ALTER ROLE ...
  # PASSWORD statement (plaintext secret) to the server log on every change.
  printf '%s\n' \
    "SET log_statement = 'none';" \
    '\getenv password ATLAS_SCOPED_ROLE_PASSWORD' \
    "SELECT format('CREATE ROLE %I LOGIN', :'role')" \
    "WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \\gexec" \
    "SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'role', :'password')" \
    "WHERE NOT EXISTS (" \
    "  SELECT 1 FROM pg_roles WHERE rolname = :'role'" \
    "  AND format('atlas.password_fingerprint=%s', :'fingerprint') =" \
    "      ANY (COALESCE(rolconfig, ARRAY[]::text[]))" \
    ") \\gexec" \
    "ALTER ROLE :\"role\" SET atlas.password_fingerprint TO :'fingerprint';" \
    | psql_admin "$PGDATABASE" -v role="$role_name" \
        -v fingerprint="$password_fingerprint"
  unset ATLAS_SCOPED_ROLE_PASSWORD
}

ensure_restricted_login() {
  ensure_login "$1" "$2"
  printf '%s\n' \
    'ALTER ROLE :"role" NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT;' \
    | psql_admin "$PGDATABASE" -v role="$1"
}

ensure_database() {
  database_name=$1
  owner_role=$2
  printf '%s\n' \
    "SELECT format('CREATE DATABASE %I OWNER %I', :'database', :'owner')" \
    "WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'database') \\gexec" \
    "SELECT format('ALTER DATABASE %I OWNER TO %I', :'database', :'owner') \\gexec" \
    "SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', :'database') \\gexec" \
    "SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'database', :'owner') \\gexec" \
    | psql_admin "$PGDATABASE" -v database="$database_name" -v owner="$owner_role"

  # A dedicated service database contains only that service's migration
  # objects.  Transfer legacy supabase_admin ownership object-by-object so an
  # upgraded service can keep running ALTER migrations without CREATEDB or
  # cross-database privileges.
  #
  # The service role owns this database and its public schema, so a planted
  # public.format(...) overload ran here as superuser on the next boot and the
  # role could make itself cluster superuser (2026-10-08 run, cycle 18). Keep
  # public off the path and qualify every built-in.
  psql_admin "$database_name" -v owner="$owner_role" <<'SQL'
SET search_path = pg_catalog, pg_temp;
ALTER SCHEMA public OWNER TO :"owner";
GRANT ALL ON SCHEMA public TO :"owner";
SELECT pg_catalog.set_config('atlas.owner', :'owner', false);
DO $body$
DECLARE
  target name := pg_catalog.current_setting('atlas.owner');
  item record;
  kind text;
BEGIN
  FOR item IN
    SELECT n.nspname, c.relname, c.relkind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname NOT LIKE 'pg_%'
      AND n.nspname <> 'information_schema'
      AND pg_catalog.pg_get_userbyid(c.relowner) <> target
      AND c.relkind IN ('r','p','S','v','m','f')
      -- A sequence a serial or identity column owns follows its table, and
      -- Postgres refuses OWNER TO on it alone.
      AND NOT (c.relkind = 'S' AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')))
  LOOP
    kind := CASE item.relkind
      WHEN 'S' THEN 'SEQUENCE'
      WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW'
      WHEN 'f' THEN 'FOREIGN TABLE'
      ELSE 'TABLE'
    END;
    EXECUTE pg_catalog.format('ALTER %s %I.%I OWNER TO %I', kind, item.nspname, item.relname, target);
  END LOOP;
  FOR item IN
    SELECT p.oid::regprocedure AS identity
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname NOT LIKE 'pg_%'
      AND n.nspname <> 'information_schema'
      AND pg_catalog.pg_get_userbyid(p.proowner) <> target
  LOOP
    EXECUTE pg_catalog.format('ALTER ROUTINE %s OWNER TO %I', item.identity, target);
  END LOOP;
END
$body$;
SQL
}

# Preserve the upstream Supabase role names and their existing ownership and
# attributes.  Only login passwords are managed here.
ensure_login "$SUPABASE_AUTH_DB_USER" "$SUPABASE_AUTH_DB_PASSWORD"
ensure_login "$SUPABASE_STORAGE_DB_USER" "$SUPABASE_STORAGE_DB_PASSWORD"
ensure_login "$SUPABASE_API_DB_USER" "$SUPABASE_API_DB_PASSWORD"

ensure_restricted_login "$SUPABASE_REALTIME_DB_USER" "$SUPABASE_REALTIME_DB_PASSWORD"
printf '%s\n' 'ALTER ROLE :"role" REPLICATION;' \
  | psql_admin "$PGDATABASE" -v role="$SUPABASE_REALTIME_DB_USER"
ensure_restricted_login "$SUPABASE_META_DB_USER" "$SUPABASE_META_DB_PASSWORD"
printf '%s\n' 'ALTER ROLE :"role" CREATEDB CREATEROLE;' \
  | psql_admin "$PGDATABASE" -v role="$SUPABASE_META_DB_USER"
ensure_restricted_login "$SUPABASE_STUDIO_DB_USER" "$SUPABASE_META_DB_PASSWORD"
ensure_restricted_login "$POSTGRES_EXPORTER_DB_USER" "$POSTGRES_EXPORTER_DB_PASSWORD"
ensure_restricted_login "$SUPAVISOR_DB_ADMIN_USER" "$SUPAVISOR_DB_ADMIN_PASSWORD"
ensure_restricted_login "$BACKEND_DB_USER" "$BACKEND_DB_PASSWORD"
# Pin the Backend role's search path (#1888). Without it, an operator overload
# planted in public, such as public.=(varchar, varchar), runs as the Backend role.
# Consumer plugin SQL must schema-qualify public objects (breaking change).
printf '%s\n' 'ALTER ROLE :"role" SET search_path = pg_catalog, pg_temp;' \
  | psql_admin "$PGDATABASE" -v role="$BACKEND_DB_USER"
ensure_restricted_login "$N8N_DB_USER" "$N8N_DB_PASSWORD"
ensure_restricted_login "$OPEN_WEBUI_DB_USER" "$OPEN_WEBUI_DB_PASSWORD"
ensure_restricted_login "$LIGHTRAG_DB_USER" "$LIGHTRAG_DB_PASSWORD"
ensure_restricted_login "$AIRFLOW_ATLAS_DB_USER" "$AIRFLOW_ATLAS_DB_PASSWORD"
ensure_restricted_login "$MCP_POSTGRES_DB_USER" "$MCP_POSTGRES_DB_PASSWORD"
ensure_restricted_login "$JUPYTER_DB_USER" "$JUPYTER_DB_PASSWORD"
ensure_restricted_login "$ZEPPELIN_DB_USER" "$ZEPPELIN_DB_PASSWORD"

ensure_restricted_login "$LITELLM_DB_USER" "$LITELLM_DB_PASSWORD"
ensure_restricted_login "$AIRFLOW_DB_USER" "$AIRFLOW_DB_PASSWORD"
ensure_restricted_login "$LANGFUSE_DB_USER" "$LANGFUSE_DB_PASSWORD"
ensure_restricted_login "$TRUEFORGE_DB_USER" "$TRUEFORGE_DB_PASSWORD"
ensure_restricted_login "$MLFLOW_DB_USER" "$MLFLOW_DB_PASSWORD"
ensure_restricted_login "$LABEL_STUDIO_DB_USER" "$LABEL_STUDIO_DB_PASSWORD"
ensure_restricted_login "$ICEBERG_DB_USER" "$ICEBERG_DB_PASSWORD"

ensure_database "$LITELLM_DB_NAME" "$LITELLM_DB_USER"
ensure_database airflow "$AIRFLOW_DB_USER"
ensure_database "$LANGFUSE_DB_NAME" "$LANGFUSE_DB_USER"
ensure_database "$TRUEFORGE_DB_NAME" "$TRUEFORGE_DB_USER"
ensure_database "$MLFLOW_DB_NAME" "$MLFLOW_DB_USER"
ensure_database "$LABEL_STUDIO_DB_NAME" "$LABEL_STUDIO_DB_USER"
ensure_database iceberg "$ICEBERG_DB_USER"
ensure_database supavisor "$SUPAVISOR_DB_ADMIN_USER"

# Shared-database service schemas and explicitly inventoried public tables.
psql_admin "$PGDATABASE" \
  -v primary_database="$PGDATABASE" \
  -v admin_role="$PGUSER" \
  -v auth_role="$SUPABASE_AUTH_DB_USER" \
  -v storage_role="$SUPABASE_STORAGE_DB_USER" \
  -v api_role="$SUPABASE_API_DB_USER" \
  -v realtime_role="$SUPABASE_REALTIME_DB_USER" \
  -v meta_role="$SUPABASE_META_DB_USER" \
  -v studio_role="$SUPABASE_STUDIO_DB_USER" \
  -v metrics_role="$POSTGRES_EXPORTER_DB_USER" \
  -v supavisor_role="$SUPAVISOR_DB_ADMIN_USER" \
  -v backend_role="$BACKEND_DB_USER" \
  -v n8n_role="$N8N_DB_USER" \
  -v openwebui_role="$OPEN_WEBUI_DB_USER" \
  -v lightrag_role="$LIGHTRAG_DB_USER" \
  -v airflow_reader="$AIRFLOW_ATLAS_DB_USER" \
  -v mcp_reader="$MCP_POSTGRES_DB_USER" \
  -v jupyter_reader="$JUPYTER_DB_USER" \
  -v zeppelin_reader="$ZEPPELIN_DB_USER" <<'SQL'
GRANT CONNECT ON DATABASE :"primary_database" TO :"auth_role", :"storage_role", :"api_role",
  :"realtime_role", :"meta_role", :"studio_role", :"metrics_role", :"backend_role", :"n8n_role",
  :"openwebui_role", :"lightrag_role", :"airflow_reader", :"mcp_reader",
  :"jupyter_reader", :"zeppelin_reader";
-- n8n's first statement is CREATE SCHEMA IF NOT EXISTS "n8n". Postgres checks
-- database CREATE before it checks whether the schema exists, so without this
-- grant n8n stops with "permission denied for database" and never starts
-- (#1824). The schema already exists and belongs to this role.
GRANT CREATE ON DATABASE :"primary_database" TO :"n8n_role";

GRANT dashboard_user TO :"meta_role";
GRANT USAGE, CREATE ON SCHEMA public TO :"meta_role";
REVOKE dashboard_user FROM :"studio_role";
GRANT pg_monitor TO :"metrics_role";
REVOKE pg_read_all_data FROM :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";
GRANT USAGE ON SCHEMA pgbouncer TO :"supavisor_role";
GRANT EXECUTE ON FUNCTION pgbouncer.get_auth(text) TO :"supavisor_role";

GRANT USAGE ON SCHEMA auth TO :"auth_role", :"openwebui_role";
GRANT ALL ON ALL TABLES IN SCHEMA auth TO :"auth_role";
GRANT ALL ON ALL SEQUENCES IN SCHEMA auth TO :"auth_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA auth TO :"auth_role";
-- Only auth.users.id: the identity-sync trigger and RLS policy test existence
-- by id. A table grant exposed password hashes and recovery tokens to a role
-- whose service runs admin-authored Python. Revoke first so re-runs narrow an
-- earlier table-level grant.
REVOKE SELECT ON auth.users FROM :"openwebui_role";
GRANT SELECT (id) ON auth.users TO :"openwebui_role";

SELECT pg_catalog.set_config('atlas.auth_role', :'auth_role', false);
SELECT set_config('atlas.storage_role', :'storage_role', false);
SELECT set_config('atlas.realtime_role', :'realtime_role', false);
DO $body$
DECLARE
  schema_name text;
  target name;
  item record;
  kind text;
BEGIN
  FOREACH schema_name IN ARRAY ARRAY['auth', 'storage', 'realtime']
  LOOP
    target := CASE schema_name
      WHEN 'auth' THEN pg_catalog.current_setting('atlas.auth_role')
      WHEN 'storage' THEN pg_catalog.current_setting('atlas.storage_role')
      ELSE pg_catalog.current_setting('atlas.realtime_role')
    END;
    EXECUTE pg_catalog.format('ALTER SCHEMA %I OWNER TO %I', schema_name, target);
    FOR item IN
      SELECT c.relname, c.relkind
      FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname=schema_name
        AND c.relkind IN ('r','p','S','v','m','f')
        -- A sequence a serial or identity column owns follows its table, and
        -- Postgres refuses OWNER TO on it alone.
        AND NOT (c.relkind = 'S' AND EXISTS (
          SELECT 1 FROM pg_catalog.pg_depend d
          WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
            AND d.objid = c.oid
            AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
            AND d.deptype IN ('a', 'i')))
        AND pg_catalog.pg_get_userbyid(c.relowner) <> target
    LOOP
      kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
        WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
      EXECUTE pg_catalog.format('ALTER %s %I.%I OWNER TO %I', kind, schema_name, item.relname, target);
    END LOOP;
    -- Independent auth application types need ownership for GoTrue migrations.
    -- Arrays and table row types follow their owning type/table instead.
    IF schema_name = 'auth' THEN
      FOR item IN
        SELECT t.typname
        FROM pg_catalog.pg_type t
        JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
        LEFT JOIN pg_catalog.pg_class c ON c.oid = t.typrelid
        WHERE n.nspname = schema_name AND t.typisdefined
          AND (t.typtype IN ('e', 'd') OR (t.typtype = 'c' AND c.relkind = 'c'))
          AND pg_catalog.pg_get_userbyid(t.typowner) <> target
          AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_depend d
            WHERE d.classid = 'pg_catalog.pg_type'::pg_catalog.regclass
              AND d.objid = t.oid
              AND d.refclassid = 'pg_catalog.pg_extension'::pg_catalog.regclass
              AND d.deptype = 'e')
      LOOP
        EXECUTE pg_catalog.format('ALTER TYPE %I.%I OWNER TO %I', schema_name, item.typname, target);
      END LOOP;
    END IF;
    FOR item IN
      SELECT p.oid::pg_catalog.regprocedure AS identity
      FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
      WHERE n.nspname=schema_name AND p.prokind <> 'a'
        AND pg_catalog.pg_get_userbyid(p.proowner) <> target
        AND (schema_name <> 'auth' OR NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_depend d
          WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass
            AND d.objid = p.oid
            AND d.refclassid = 'pg_catalog.pg_extension'::pg_catalog.regclass
            AND d.deptype = 'e'))
    LOOP
      EXECUTE pg_catalog.format('ALTER ROUTINE %s OWNER TO %I', item.identity, target);
    END LOOP;
  END LOOP;

  -- Realtime's pinned application-repository migrations manage these tables
  -- in public. Keep the shared GoTrue/Ecto schema_migrations tracker owned by
  -- the platform admin, but transfer every Realtime-only management relation.
  target := pg_catalog.current_setting('atlas.realtime_role');
  FOR item IN
    SELECT c.relname, c.relkind
    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public'
      AND (c.relname = ANY (ARRAY['tenants','extensions','feature_flags'])
           OR c.relname LIKE 'tenants_%'
           OR c.relname LIKE 'extensions_%'
           OR c.relname LIKE 'feature_flags_%')
      AND c.relkind IN ('r','p','S','v','m','f')
      -- A sequence a serial or identity column owns follows its table, and
      -- Postgres refuses OWNER TO on it alone.
      AND NOT (c.relkind = 'S' AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')))
      AND pg_catalog.pg_get_userbyid(c.relowner) <> target
  LOOP
    kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
    EXECUTE pg_catalog.format('ALTER %s public.%I OWNER TO %I', kind, item.relname, target);
  END LOOP;
END
$body$;

GRANT ALL ON SCHEMA storage TO :"storage_role";
GRANT ALL ON ALL TABLES IN SCHEMA storage TO :"storage_role";
GRANT ALL ON ALL SEQUENCES IN SCHEMA storage TO :"storage_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA storage TO :"storage_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"storage_role" IN SCHEMA storage
  GRANT ALL ON TABLES TO :"storage_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"storage_role" IN SCHEMA storage
  GRANT ALL ON SEQUENCES TO :"storage_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"storage_role" IN SCHEMA storage
  GRANT EXECUTE ON FUNCTIONS TO :"storage_role";

-- Contract the authority of the one prior Backend identity recorded by Atlas
-- before applying any current-role grants. A retired Backend identity may be
-- deliberately reassigned to a current read-only role in the same run.
-- The database-owned setting is the durable source after this version; the
-- exact platform policy is a one-time upgrade fallback for existing installs.
-- Refuse an ambiguous fallback instead of revoking an arbitrary principal.
SELECT set_config('atlas.backend_role', :'backend_role', false);
DO $body$
DECLARE
  current_backend name := current_setting('atlas.backend_role');
  prior_backend name;
  fallback_count integer := 0;
  relation_name text;
BEGIN
  SELECT r.rolname
    INTO prior_backend
    FROM pg_db_role_setting settings
    CROSS JOIN LATERAL unnest(settings.setconfig) AS item(config)
    JOIN pg_roles r
      ON r.rolname = substr(
        item.config, length('atlas.managed_backend_role=') + 1
      )
   WHERE settings.setdatabase = (
           SELECT oid FROM pg_database WHERE datname = current_database()
         )
     AND settings.setrole = 0
     AND item.config LIKE 'atlas.managed_backend_role=%';

  IF prior_backend IS NULL THEN
    SELECT count(*), min(role_entry.rolname)
      INTO fallback_count, prior_backend
      FROM pg_policy policy
      JOIN pg_class relation ON relation.oid = policy.polrelid
      JOIN pg_namespace relation_ns ON relation_ns.oid = relation.relnamespace
      CROSS JOIN LATERAL unnest(policy.polroles) AS policy_role(role_oid)
      JOIN pg_roles role_entry ON role_entry.oid = policy_role.role_oid
     WHERE relation_ns.nspname = 'public'
       AND relation.relname = 'memory_facts'
       AND policy.polname = 'Atlas backend direct role access';
    IF fallback_count > 1 THEN
      RAISE EXCEPTION
        'managed Backend policy has % principals; refusing ambiguous rotation',
        fallback_count;
    END IF;
  END IF;

  IF prior_backend IS NULL OR prior_backend = current_backend THEN
    RETURN;
  END IF;

  FOREACH relation_name IN ARRAY ARRAY[
    'research_sessions', 'research_results', 'research_sources', 'research_logs',
    'memory_facts', 'memory_sessions', 'memory_consolidation_log',
    'memory_embedding_schema_state', 'media_spend_ledger'
  ]
  LOOP
    EXECUTE format(
      'REVOKE ALL PRIVILEGES ON TABLE public.%I FROM %I',
      relation_name, prior_backend
    );
  END LOOP;

  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.contract_memory_embedding_dimension(integer) FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.contract_memory_embedding_contract(text,integer,bigint) FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.set_memory_weaviate_rebuild_required(boolean) FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.mark_memory_weaviate_dirty() FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.ensure_memory_weaviate_identity(text,integer) FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.complete_memory_weaviate_rebuild(bigint) FROM %I',
    prior_backend
  );
  EXECUTE format(
    'REVOKE ALL PRIVILEGES ON FUNCTION '
    'public.complete_memory_weaviate_rebuild(bigint,text,integer) FROM %I',
    prior_backend
  );
END
$body$;

SELECT format('GRANT authenticator TO %I', :'api_role')
WHERE :'api_role' <> 'authenticator' \gexec
GRANT ALL ON SCHEMA realtime TO :"realtime_role";
GRANT USAGE, CREATE ON SCHEMA public TO :"realtime_role";
GRANT ALL ON ALL SEQUENCES IN SCHEMA realtime TO :"realtime_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA realtime TO :"realtime_role";
-- Realtime owns every table in its schema (the ownership pass above), so it
-- needs no bulk table grant there. Its reads in public are limited to the
-- tracker below. Streaming runs through its replication slot, and RLS checks
-- run as the subscriber role, so no application table is granted to it.
-- Installs that ran the former bulk grant still hold table-level SELECT in
-- their ACLs, so every run revokes it. Relations Realtime owns (tenants,
-- extensions, feature_flags) are skipped: revoking an owner's own privileges
-- would lock Realtime out of them.
BEGIN;
SELECT format('REVOKE SELECT ON TABLE %I.%I FROM %I',
              n.nspname, c.relname, :'realtime_role')
FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND pg_catalog.pg_get_userbyid(c.relowner) <> :'realtime_role' \gexec
GRANT SELECT ON public.schema_migrations TO :"realtime_role";
COMMIT;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.schema_migrations TO
  :"auth_role", :"realtime_role";
SELECT set_config('atlas.auth_role', :'auth_role', false);
DO $body$
DECLARE
  policy_name text := 'Atlas upstream migration roles';
  auth_target name := current_setting('atlas.auth_role');
  realtime_target name := current_setting('atlas.realtime_role');
BEGIN
  EXECUTE format('DROP POLICY IF EXISTS %I ON public.schema_migrations', policy_name);
  EXECUTE format(
    'CREATE POLICY %I ON public.schema_migrations FOR ALL TO %I, %I '
    'USING (true) WITH CHECK (true)',
    policy_name, auth_target, realtime_target
  );
END
$body$;
ALTER DEFAULT PRIVILEGES FOR ROLE :"realtime_role" IN SCHEMA realtime
  GRANT ALL ON TABLES TO :"realtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"realtime_role" IN SCHEMA realtime
  GRANT ALL ON SEQUENCES TO :"realtime_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"realtime_role" IN SCHEMA realtime
  GRANT EXECUTE ON FUNCTIONS TO :"realtime_role";

GRANT USAGE ON SCHEMA public, n8n, storage TO
  :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";
GRANT SELECT ON ALL TABLES IN SCHEMA public, n8n, storage TO
  :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO
    :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";
ALTER DEFAULT PRIVILEGES FOR ROLE :"n8n_role" IN SCHEMA n8n
  REVOKE SELECT ON TABLES FROM
    :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";
ALTER DEFAULT PRIVILEGES FOR ROLE :"storage_role" IN SCHEMA storage
  GRANT SELECT ON TABLES TO
    :"airflow_reader", :"mcp_reader", :"jupyter_reader", :"zeppelin_reader";

-- The bulk grant above also sweeps in tables Open WebUI and n8n create
-- (none have RLS). Keep stored credentials away from the readers, which back
-- the MCP Postgres tool and notebooks: whole credential tables are revoked,
-- and account tables keep every column except the secret ones. Re-applied on
-- each boot, right after the bulk grant re-adds table-level SELECT. n8n
-- tables created after this script (first boot, upgrades) stay closed to
-- the readers until the next boot grants them and re-applies this revoke.
SELECT format('REVOKE SELECT ON %s FROM %I, %I, %I, %I', c.oid::regclass,
              :'airflow_reader', :'mcp_reader', :'jupyter_reader', :'zeppelin_reader')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND (n.nspname, c.relname) IN (
    ('public', 'auth'), ('public', 'config'), ('public', 'oauth_session'),
    ('public', 'api_key'), ('n8n', 'user_api_keys'), ('n8n', 'credentials_entity'),
    ('n8n', 'oauth_access_tokens'), ('n8n', 'oauth_refresh_tokens'),
    ('n8n', 'oauth_authorization_codes'), ('n8n', 'oauth_clients'),
    ('n8n', 'secrets_provider_connection'), ('n8n', 'deployment_key'), ('n8n', 'settings'),
    ('n8n', 'event_destinations'), ('n8n', 'variables'),
    ('public', 'user'), ('n8n', 'user'), ('public', 'tool'), ('public', 'function')) \gexec
SELECT format('GRANT SELECT (%s) ON %I.%I TO %I, %I, %I, %I',
              string_agg(quote_ident(column_name), ', ' ORDER BY ordinal_position),
              table_schema, table_name,
              :'airflow_reader', :'mcp_reader', :'jupyter_reader', :'zeppelin_reader')
FROM information_schema.columns
WHERE (table_schema, table_name) IN
    (('public', 'user'), ('n8n', 'user'), ('public', 'tool'), ('public', 'function'))
  AND column_name NOT IN ('api_key', 'password', 'mfaSecret', 'mfaRecoveryCodes', 'valves')
  AND NOT (table_schema = 'public' AND table_name = 'user' AND column_name = 'settings')
GROUP BY table_schema, table_name \gexec

-- storage.buckets and storage.objects use row-level security (04-storage.sql,
-- #1887). The readers and Studio keep their read access through this policy;
-- anon and authenticated have none. Drop and recreate in one transaction so a
-- renamed role is picked up without a window with no policy.
BEGIN;
SELECT format('DROP POLICY IF EXISTS atlas_reader_select ON storage.%I', t)
FROM unnest(ARRAY['buckets', 'objects']) AS t \gexec
SELECT format('CREATE POLICY atlas_reader_select ON storage.%I FOR SELECT TO %I, %I, %I, %I, %I USING (true)',
              t, :'airflow_reader', :'mcp_reader', :'jupyter_reader', :'zeppelin_reader', :'studio_role')
FROM unnest(ARRAY['buckets', 'objects']) AS t \gexec
COMMIT;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"backend_role";

GRANT SELECT, INSERT, UPDATE, DELETE ON
  public.research_sessions, public.research_results, public.research_sources,
  public.research_logs, public.memory_facts, public.memory_sessions,
  public.memory_consolidation_log, public.media_spend_ledger
TO :"backend_role";

GRANT SELECT ON public.memory_embedding_schema_state TO :"backend_role";

REVOKE ALL ON FUNCTION public.contract_memory_embedding_dimension(integer)
    FROM :"backend_role";
GRANT EXECUTE ON FUNCTION public.contract_memory_embedding_contract(text, integer, bigint)
    TO :"backend_role";
GRANT EXECUTE ON FUNCTION public.set_memory_weaviate_rebuild_required(boolean)
TO :"backend_role";
GRANT EXECUTE ON FUNCTION public.mark_memory_weaviate_dirty()
TO :"backend_role";
GRANT EXECUTE ON FUNCTION public.ensure_memory_weaviate_identity(text, integer)
TO :"backend_role";
REVOKE ALL ON FUNCTION public.complete_memory_weaviate_rebuild(bigint)
FROM :"backend_role";
GRANT EXECUTE ON FUNCTION public.complete_memory_weaviate_rebuild(bigint, text, integer)
TO :"backend_role";

DO $body$
DECLARE
  relation_name text;
  policy_name text := 'Atlas backend direct role access';
  target name := current_setting('atlas.backend_role');
BEGIN
  FOREACH relation_name IN ARRAY ARRAY[
    'research_sessions', 'research_results', 'research_sources', 'research_logs',
    'memory_facts', 'memory_sessions', 'memory_consolidation_log',
    'media_spend_ledger'
  ]
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', policy_name, relation_name);
    EXECUTE format(
      'CREATE POLICY %I ON public.%I FOR ALL TO %I USING (true) WITH CHECK (true)',
      policy_name, relation_name, target
    );
  END LOOP;
END
$body$;

-- The embedding schema singleton is internal control-plane state. Backend must
-- inspect it, but it does not need INSERT/UPDATE/DELETE and PostgREST JWT roles
-- receive no policy at all. Keep this separate from the FOR ALL data-table loop
-- so future edits cannot silently widen the direct role's access.
DO $body$
DECLARE
  policy_name text := 'Atlas backend schema-state read';
  target name := current_setting('atlas.backend_role');
BEGIN
  EXECUTE format(
    'DROP POLICY IF EXISTS %I ON public.memory_embedding_schema_state',
    policy_name
  );
  EXECUTE format(
    'CREATE POLICY %I ON public.memory_embedding_schema_state FOR SELECT TO %I USING (true)',
    policy_name, target
  );
END
$body$;

-- Record the successfully provisioned identity only after its grants and both
-- policy families are current. format(%I/%L) protects arbitrary valid names.
SELECT format(
  'ALTER DATABASE %I SET atlas.managed_backend_role TO %L',
  current_database(), :'backend_role'
) \gexec

ALTER SCHEMA n8n OWNER TO :"n8n_role";
REVOKE ALL ON SCHEMA n8n FROM PUBLIC;
REVOKE ALL ON SCHEMA n8n FROM :"admin_role";
GRANT ALL ON SCHEMA n8n TO :"n8n_role";
GRANT ALL ON ALL TABLES IN SCHEMA n8n TO :"n8n_role";
GRANT ALL ON ALL SEQUENCES IN SCHEMA n8n TO :"n8n_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA n8n TO :"n8n_role";

GRANT USAGE, CREATE ON SCHEMA public TO :"openwebui_role", :"lightrag_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON public.users TO :"openwebui_role";
-- public.users has row-level security, and open-webui-init's identity-sync
-- trigger runs as this direct role (no auth.uid()/auth.role() claims). Without
-- a policy naming it, every Open WebUI signup, including the first admin,
-- failed with "new row violates row-level security policy". The policy covers
-- only identities with no GoTrue (auth.users) row, the only rows the trigger
-- writes: memory/research rows cascade from public.users, so the Open WebUI
-- credential must not be able to delete or rewrite Backend/GoTrue identities.
SELECT set_config('atlas.openwebui_sync_role', :'openwebui_role', false);
DO $body$
DECLARE
  policy_name text := 'Atlas open-webui identity sync';
  target name := current_setting('atlas.openwebui_sync_role');
BEGIN
  EXECUTE format('DROP POLICY IF EXISTS %I ON public.users', policy_name);
  EXECUTE format(
    'CREATE POLICY %I ON public.users FOR ALL TO %I '
    'USING (NOT EXISTS (SELECT 1 FROM auth.users a WHERE a.id = public.users.id)) '
    'WITH CHECK (NOT EXISTS (SELECT 1 FROM auth.users a WHERE a.id = public.users.id))',
    policy_name, target
  );
END
$body$;

SELECT format('CREATE SCHEMA IF NOT EXISTS lightrag AUTHORIZATION %I', :'lightrag_role') \gexec
ALTER SCHEMA lightrag OWNER TO :"lightrag_role";
REVOKE ALL ON SCHEMA lightrag FROM PUBLIC;
GRANT ALL ON SCHEMA lightrag TO :"lightrag_role";
GRANT ALL ON ALL TABLES IN SCHEMA lightrag TO :"lightrag_role";
GRANT ALL ON ALL SEQUENCES IN SCHEMA lightrag TO :"lightrag_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA lightrag TO :"lightrag_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"lightrag_role" IN SCHEMA lightrag
  GRANT ALL ON TABLES TO :"lightrag_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"lightrag_role" IN SCHEMA lightrag
  GRANT ALL ON SEQUENCES TO :"lightrag_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"lightrag_role" IN SCHEMA lightrag
  GRANT EXECUTE ON FUNCTIONS TO :"lightrag_role";

SELECT set_config('atlas.n8n_role', :'n8n_role', false);
SELECT set_config('atlas.openwebui_role', :'openwebui_role', false);
SELECT set_config('atlas.lightrag_role', :'lightrag_role', false);
DO $body$
DECLARE
  item record;
  target name;
  kind text;
BEGIN
  -- Existing n8n migrations must become owned by the scoped role.
  target := current_setting('atlas.n8n_role');
  FOR item IN
    SELECT n.nspname, c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'n8n' AND c.relkind IN ('r','p','S','v','m','f')
      -- A sequence a serial or identity column owns follows its table, and
      -- Postgres refuses OWNER TO on it alone.
      AND NOT (c.relkind = 'S' AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')))
      AND pg_get_userbyid(c.relowner) <> target
  LOOP
    kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
    EXECUTE format('ALTER %s %I.%I OWNER TO %I', kind, item.nspname, item.relname, target);
  END LOOP;
  FOR item IN
    SELECT p.oid::regprocedure AS identity
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'n8n' AND pg_get_userbyid(p.proowner) <> target
  LOOP
    EXECUTE format('ALTER ROUTINE %s OWNER TO %I', item.identity, target);
  END LOOP;

  -- Open WebUI owns these public tables in the pinned v0.6.32 migration set.
  target := current_setting('atlas.openwebui_role');
  FOR item IN
    SELECT c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relname = ANY (ARRAY[
        'alembic_version','auth','chat','channel','channel_member','chatidtag',
        'config','document','feedback','file','folder','function','group','knowledge',
        'memory','message','message_reaction','model','note','oauth_session','prompt',
        'tag','tool','user'
      ])
      AND c.relkind IN ('r','p','S','v','m','f')
      AND pg_get_userbyid(c.relowner) <> target
  LOOP
    kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
    EXECUTE format('ALTER %s public.%I OWNER TO %I', kind, item.relname, target);
  END LOOP;

  -- LightRAG prefixes every PGVectorStorage relation with its workspace.
  target := current_setting('atlas.lightrag_role');
  FOR item IN
    SELECT c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'lightrag'
      AND c.relkind IN ('r','p','S','v','m','f')
      -- Column-owned sequences follow the table; catalog order is irrelevant.
      AND NOT (c.relkind = 'S' AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')))
      AND pg_get_userbyid(c.relowner) <> target
  LOOP
    kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
    EXECUTE format('ALTER %s lightrag.%I OWNER TO %I', kind, item.relname, target);
  END LOOP;
  FOR item IN
    SELECT p.oid::regprocedure AS identity
    FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    WHERE n.nspname='lightrag' AND pg_get_userbyid(p.proowner) <> target
  LOOP
    EXECUTE format('ALTER ROUTINE %s OWNER TO %I', item.identity, target);
  END LOOP;
  FOR item IN
    SELECT c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND lower(c.relname) LIKE 'lightrag%'
      AND c.relkind IN ('r','p','S','v','m','f')
      -- A sequence a serial or identity column owns follows its table, and
      -- Postgres refuses OWNER TO on it alone.
      AND NOT (c.relkind = 'S' AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_depend d
        WHERE d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.objid = c.oid
          AND d.refclassid = 'pg_catalog.pg_class'::pg_catalog.regclass
          AND d.deptype IN ('a', 'i')))
      AND pg_get_userbyid(c.relowner) <> target
  LOOP
    kind := CASE item.relkind WHEN 'S' THEN 'SEQUENCE' WHEN 'v' THEN 'VIEW'
      WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END;
    EXECUTE format('ALTER %s public.%I OWNER TO %I', kind, item.relname, target);
  END LOOP;
END
$body$;

-- Studio exposes a distinct read-only SQL-editor identity. The pinned Studio
-- image has one password field for both editor identities, so it shares the
-- Meta interface password without sharing Meta's membership or authority.
-- It cannot read auth, which holds password hashes and refresh tokens (#2188).
-- Installs that ran the former bulk grant still hold table-level SELECT there,
-- and REVOKE ON SCHEMA leaves it in place, so every run revokes it too.
REVOKE ALL ON SCHEMA auth, public, realtime, storage, n8n, lightrag
  FROM :"studio_role";
REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"auth_role" IN SCHEMA auth
  REVOKE SELECT ON TABLES FROM :"studio_role";
GRANT USAGE ON SCHEMA public, realtime, storage, n8n, lightrag
  TO :"studio_role";
GRANT SELECT ON ALL TABLES IN SCHEMA public, realtime, storage, n8n, lightrag
  TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"admin_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"meta_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"realtime_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"openwebui_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"lightrag_role" IN SCHEMA public
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"realtime_role" IN SCHEMA realtime
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"storage_role" IN SCHEMA storage
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"n8n_role" IN SCHEMA n8n
  GRANT SELECT ON TABLES TO :"studio_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"lightrag_role" IN SCHEMA lightrag
  GRANT SELECT ON TABLES TO :"studio_role";
SQL

echo "scoped-roles: roles, ownership, and grants are current"
