"""Database grants of Supabase Realtime and Studio's read-only login.

Realtime reads its tracker in public, nothing else. Studio's read-only SQL
identity reads no table in auth (#2188).

The static checks read the scoped-roles script. The live check runs it against
the disposable supabase/postgres drill database, first restoring the bulk
SELECT that earlier installs hold, then probing what the scoped login can read.
The live checks skip locally without docker or the pinned image, and fail in CI,
as the other role drills do.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.test_database_role_boundaries import (
    TEST_SECRETS,
    DisposablePostgres,
    disposable_postgres,
)


REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE_SCRIPT = REPO_ROOT / "services/supabase/db/scripts/05-scoped-roles.sh"
# Realtime's application-repository tracker is the only public table it names.
REALTIME_PUBLIC_TABLES = {"public.schema_migrations"}
REALTIME_LOGIN = TEST_SECRETS["SUPABASE_REALTIME_DB_USER"]
REALTIME_PASSWORD = TEST_SECRETS["SUPABASE_REALTIME_DB_PASSWORD"]
UNLISTED_TABLE = "realtime_drill_unlisted"
STUDIO_LOGIN = TEST_SECRETS["SUPABASE_STUDIO_DB_USER"]
STUDIO_PASSWORD = TEST_SECRETS["SUPABASE_META_DB_PASSWORD"]
STUDIO_READABLE_SCHEMAS = {"public", "realtime", "storage", "n8n", "lightrag"}
# Tables outside Realtime's ownership that the Realtime login reads by a direct
# grant. PUBLIC-wide grants (for example PostGIS metadata) are excluded.
READABLE_PUBLIC_TABLES_SQL = (
    "SELECT coalesce(string_agg(c.relname, ',' ORDER BY c.relname), '') "
    "FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) a "
    "WHERE n.nspname = 'public' "
    "AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "AND a.grantee = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = 'atlas_realtime') "
    "AND a.privilege_type = 'SELECT' "
    "AND a.grantee <> c.relowner"
)
SQL_COMMENT_LINE = re.compile(r"^\s*(?:--|#).*$", re.MULTILINE)


def _statements(script: str) -> list[str]:
    text = SQL_COMMENT_LINE.sub("", script)
    return [part.strip() for part in text.split(";") if part.strip()]


def _realtime_grants(script: str) -> list[str]:
    return [
        statement
        for statement in _statements(script)
        if re.match(r"GRANT\b", statement, re.IGNORECASE)
        and re.search(r"\bTO\b.*realtime_role", statement, re.IGNORECASE | re.DOTALL)
    ]


def _realtime_public_objects(script: str) -> set[str]:
    named: set[str] = set()
    for statement in _realtime_grants(script):
        target = re.search(
            r"\bON\s+(?:TABLE\s+)?(?P<objects>.+?)\s+TO\b",
            statement,
            re.IGNORECASE | re.DOTALL,
        )
        if target is None:
            continue
        for item in target.group("objects").split(","):
            if item.strip().startswith("public."):
                named.add(item.strip())
    return named


def test_realtime_role_has_no_all_tables_grant() -> None:
    script = ROLE_SCRIPT.read_text(encoding="utf-8")
    bulk = [
        statement
        for statement in _realtime_grants(script)
        if re.search(r"\bON\s+ALL\s+TABLES\b", statement, re.IGNORECASE)
    ]
    assert bulk == []


def test_realtime_role_names_only_its_tracker_in_public() -> None:
    script = ROLE_SCRIPT.read_text(encoding="utf-8")
    assert _realtime_public_objects(script) == REALTIME_PUBLIC_TABLES


def test_scoped_realtime_login_reads_only_its_tracker_in_public(
    disposable_postgres: DisposablePostgres,
) -> None:
    admin = disposable_postgres.admin_password
    disposable_postgres.sql(
        f"CREATE TABLE public.{UNLISTED_TABLE}(value text); "
        f"INSERT INTO public.{UNLISTED_TABLE} VALUES ('private')",
        password=admin,
    )
    # Installs that ran the former script hold the bulk SELECT in their ACLs.
    # A re-run has to take it back, so recreate that state before running it.
    disposable_postgres.sql(
        "GRANT SELECT ON ALL TABLES IN SCHEMA public TO atlas_realtime",
        password=admin,
    )
    disposable_postgres.run_init()

    readable = disposable_postgres.sql(
        READABLE_PUBLIC_TABLES_SQL, password=admin,
    ).stdout.strip()
    assert readable == "schema_migrations"

    denied = disposable_postgres.network_sql(
        f"SELECT count(*) FROM public.{UNLISTED_TABLE}",
        user=REALTIME_LOGIN, password=REALTIME_PASSWORD, check=False,
    )
    assert denied.returncode != 0
    assert f"permission denied for table {UNLISTED_TABLE}" in denied.stderr

    tracker = disposable_postgres.network_sql(
        "SELECT count(*) FROM public.schema_migrations",
        user=REALTIME_LOGIN, password=REALTIME_PASSWORD,
    )
    assert tracker.stdout.strip().isdigit()


def _studio_grants(script: str) -> list[str]:
    return [
        statement
        for statement in _statements(script)
        if re.search(r"\bGRANT\b.*\bTO\b.*studio_role", statement, re.IGNORECASE | re.DOTALL)
    ]


def test_studio_role_is_granted_nothing_in_auth() -> None:
    script = ROLE_SCRIPT.read_text(encoding="utf-8")
    grants = _studio_grants(script)
    assert grants
    assert [grant for grant in grants if re.search(r"\bauth\b", grant)] == []

    bulk = [grant for grant in grants if re.search(r"\bIN SCHEMA\b.*\bTO\b", grant, re.DOTALL)]
    named = {
        schema.strip()
        for grant in bulk
        for schema in re.search(r"\bIN SCHEMA\s+(.+?)\s+(?:GRANT|TO)\b", grant, re.DOTALL)
        .group(1).split(",")
    }
    assert named == STUDIO_READABLE_SCHEMAS


def test_studio_role_loses_the_auth_grants_of_earlier_installs() -> None:
    script = " ".join(ROLE_SCRIPT.read_text(encoding="utf-8").split())
    assert 'REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM :"studio_role";' in script
    assert (
        'ALTER DEFAULT PRIVILEGES FOR ROLE :"auth_role" IN SCHEMA auth '
        'REVOKE SELECT ON TABLES FROM :"studio_role";'
    ) in script


def test_studio_login_cannot_read_auth_after_an_upgrade(
    disposable_postgres: DisposablePostgres,
) -> None:
    admin = disposable_postgres.admin_password
    # What installs that ran the former script hold in their ACLs.
    disposable_postgres.sql(
        "GRANT USAGE ON SCHEMA auth TO atlas_studio_readonly; "
        "GRANT SELECT ON ALL TABLES IN SCHEMA auth TO atlas_studio_readonly; "
        "ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth "
        "GRANT SELECT ON TABLES TO atlas_studio_readonly",
        password=admin,
    )

    def studio(query: str, **kwargs):
        return disposable_postgres.network_sql(
            query, user=STUDIO_LOGIN, password=STUDIO_PASSWORD, **kwargs,
        )

    assert studio("SELECT count(*) FROM auth.users").stdout.strip().isdigit()

    disposable_postgres.run_init()
    disposable_postgres.sql(
        "SET ROLE supabase_auth_admin; CREATE TABLE auth.studio_drill_later(value text)",
        password=admin,
    )

    held = disposable_postgres.sql(
        "SELECT count(*) FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'auth' AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
        "AND has_table_privilege('atlas_studio_readonly', c.oid, 'SELECT')",
        password=admin,
    ).stdout.strip()
    assert held == "0"

    denied = studio("SELECT count(*) FROM auth.users", check=False)
    assert denied.returncode != 0
    assert "permission denied for schema auth" in denied.stderr
    tracker = studio("SELECT count(*) FROM public.schema_migrations")
    assert tracker.stdout.strip().isdigit()
