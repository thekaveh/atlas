from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from core.config_parser import ConfigParser
from services.service_config import ServiceConfig
from services.topology import get_topology, invalidate_cache
from tracks import is_in_track, load_tracks
from utils.source_override_manager import SourceOverrideManager


REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICE_DIR = REPO_ROOT / "services" / "mcp-servers"
MANIFEST = SERVICE_DIR / "service.yml"
COMPOSE = SERVICE_DIR / "compose.yml"
README = SERVICE_DIR / "README.md"
RUNTIME = SERVICE_DIR / "runtime" / "atlas_mcp_server.py"
NEO4J_COMPOSE = REPO_ROOT / "services" / "neo4j" / "compose.yml"


def _manifest() -> dict:
    return yaml.safe_load(MANIFEST.read_text())


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


def _runtime_module():
    spec = importlib.util.spec_from_file_location("atlas_mcp_server", RUNTIME)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _assert_contains(text, fragments):
    missing = tuple(fragment for fragment in fragments if fragment not in text)
    assert missing == ()


def test_mcp_servers_manifest_admission_contract() -> None:
    manifest = _manifest()

    assert manifest["name"] == "mcp-servers"
    assert manifest["category"] == "agents"
    assert manifest["containers"] == ["mcp-servers"]
    assert manifest["sources"]["var"] == "MCP_SERVERS_SOURCE"
    assert manifest["sources"]["default"] == "disabled"
    assert {option["id"] for option in manifest["sources"]["options"]} == {
        "container",
        "disabled",
    }
    assert manifest["depends_on"]["required"] == ["supabase", "neo4j", "searxng"]
    assert manifest["data_flow"]["calls"] == ["supabase", "neo4j", "searxng"]

    env_vars = {entry["name"]: entry for entry in manifest["env"]}
    assert env_vars["MCP_SERVERS_SOURCE"]["default"] == "disabled"
    assert env_vars["MCP_SERVERS_SCALE"]["auto_managed"] is True
    assert "default" not in env_vars["MCP_SERVERS_PORT"]

    row = manifest["rows"][0]
    assert row["display_name"] == "Curated MCP Servers"
    assert row["source_var"] == "MCP_SERVERS_SOURCE"
    assert row["port_var"] == "MCP_SERVERS_PORT"
    assert row["scale_var"] == "MCP_SERVERS_SCALE"
    assert row["alias"] == "mcp.localhost"


def test_mcp_servers_topology_alias_and_env_example_contract() -> None:
    invalidate_cache()
    topology = get_topology(REPO_ROOT / "services")
    rows = [row for row in topology.rows if row.manifest == "mcp-servers"]

    assert len(rows) == 1
    assert rows[0].category == "agents"
    assert rows[0].alias == "mcp.localhost"
    assert "mcp.localhost" in topology.aliases
    assert "MCP_SERVERS_PORT" in topology.port_defaults

    env_example = (REPO_ROOT / ".env.example").read_text()
    for expected in (
        "MCP_SERVERS_SOURCE=disabled",
        "MCP_SERVERS_IMAGE=python:3.12.14-slim",
        "MCP_SERVERS_PORT=",
        "MCP_SERVERS_SCALE=",
        "MCP_POSTGRES_MAX_ROWS=50",
        "MCP_SEARXNG_MAX_RESULTS=5",
        "MCP_TOOL_TIMEOUT_SECONDS=15",
    ):
        assert expected in env_example


def test_mcp_servers_track_membership_is_rag_and_engineering_only() -> None:
    registry = load_tracks()

    for track_key in ("gen-ai-rag", "gen-ai-eng", "all"):
        assert is_in_track(
            registry.by_key[track_key],
            "mcp-servers",
            always_on=registry.always_on,
        )

    for track_key in ("gen-ai-creative", "ml-eng", "data-eng"):
        assert not is_in_track(
            registry.by_key[track_key],
            "mcp-servers",
            always_on=registry.always_on,
        )


def test_mcp_servers_source_cli_mapping_exists() -> None:
    mgr = SourceOverrideManager(ConfigParser(str(REPO_ROOT)))

    assert mgr.source_mapping["mcp_servers_source"] == "MCP_SERVERS_SOURCE"
    assert mgr.collect_overrides(mcp_servers_source="container") == {
        "MCP_SERVERS_SOURCE": "container",
    }


def test_mcp_servers_scale_generation_and_dependency_gates() -> None:
    sc = ServiceConfig(config_parser=MagicMock())

    sc.service_sources = {
        "MCP_SERVERS_SOURCE": "disabled",
        "NEO4J_GRAPH_DB_SOURCE": "disabled",
        "SEARXNG_SOURCE": "disabled",
    }
    assert sc._generate_mcp_servers_config() == {"MCP_SERVERS_SCALE": "0"}

    sc.service_sources = {
        "MCP_SERVERS_SOURCE": "container",
        "NEO4J_GRAPH_DB_SOURCE": "container",
        "SEARXNG_SOURCE": "container",
    }
    assert sc._generate_mcp_servers_config() == {"MCP_SERVERS_SCALE": "1"}

    sc.service_sources = {
        "MCP_SERVERS_SOURCE": "container",
        "NEO4J_GRAPH_DB_SOURCE": "disabled",
        "SEARXNG_SOURCE": "container",
    }
    with pytest.raises(ValueError, match="MCP Servers require Neo4j"):
        sc._generate_mcp_servers_config()

    sc.service_sources = {
        "MCP_SERVERS_SOURCE": "container",
        "NEO4J_GRAPH_DB_SOURCE": "container",
        "SEARXNG_SOURCE": "disabled",
    }
    with pytest.raises(ValueError, match="MCP Servers require SearXNG"):
        sc._generate_mcp_servers_config()

    sc.service_sources = {
        "MCP_SERVERS_SOURCE": "container",
        "NEO4J_GRAPH_DB_SOURCE": "localhost",
        "SEARXNG_SOURCE": "container",
    }
    with pytest.raises(ValueError, match="MCP Servers require in-stack Neo4j"):
        sc._generate_mcp_servers_config()


def test_mcp_servers_compose_contract() -> None:
    service = _compose()["services"]["mcp-servers"]

    assert service["build"]["context"] == "./runtime"
    assert service["build"]["dockerfile"] == "../build/Dockerfile"
    assert service["build"]["args"]["BASE_IMAGE"] == "${MCP_SERVERS_IMAGE:-python:3.12.14-slim}"
    assert service["image"] == "${PROJECT_NAME}-mcp-servers:local"
    assert service["ports"] == ["127.0.0.1:${MCP_SERVERS_PORT}:8000"]
    assert service["environment"]["MCP_POSTGRES_MAX_ROWS"] == "${MCP_POSTGRES_MAX_ROWS:-50}"
    assert service["environment"]["MCP_SEARXNG_MAX_RESULTS"] == "${MCP_SEARXNG_MAX_RESULTS:-5}"
    assert service["environment"]["SEARXNG_URL"] == "http://searxng:8080"
    assert service["environment"]["NEO4J_URI"] == "${NEO4J_URI}"
    assert service["depends_on"]["supabase-db-init"]["condition"] == "service_completed_successfully"
    assert service["depends_on"]["neo4j-graph-db"]["condition"] == "service_started"
    assert service["depends_on"]["searxng"]["condition"] == "service_started"


def test_mcp_runtime_guards_reject_write_and_unbounded_inputs() -> None:
    runtime = _runtime_module()

    assert runtime.is_safe_postgres_read("select * from public.users")
    assert runtime.is_safe_postgres_read("with rows as (select 1) select * from rows")
    assert runtime.is_safe_postgres_read("show search_path")
    assert not runtime.is_safe_postgres_read("select 1; drop table public.users")
    assert not runtime.is_safe_postgres_read("insert into public.users values (1)")
    assert not runtime.is_safe_postgres_read("/* hidden */ delete from public.users")

    assert runtime.is_safe_neo4j_read("MATCH (n) RETURN n LIMIT 5")
    assert runtime.is_safe_neo4j_read("CALL db.labels()")
    assert not runtime.is_safe_neo4j_read("CREATE (n:User)")
    assert not runtime.is_safe_neo4j_read("MATCH (n) DETACH DELETE n")
    # APOC core is loaded: its load/periodic/cypher procedures send HTTP or run
    # writes from a read-only session; backticks/spaces must not hide them.
    assert runtime.is_safe_neo4j_read("CALL apoc.meta.data()")
    for escape in (
        "MATCH (n) WITH count(n) AS c CALL apoc.load.jsonParams('http://ollama:11434/x', {}, '{}') "
        "YIELD value RETURN value",
        "MATCH (n) CALL `apoc`.periodic.iterate('MATCH (m) RETURN m', 'DETACH DELETE m', {}) YIELD batches RETURN batches",
        "RETURN apoc . cypher.runFirstColumnSingle('CREATE (x) RETURN x', {})",
        # live-confirmed bypasses of name filters (Neo4j 5.26.31 + APOC core)
        "CALL apoc.meta.graph.of('CALL ap'+'oc.load.json(\"http://x\") YIELD value RETURN value') "
        "YIELD nodes RETURN size(nodes)",
        "CALL \\u0061poc.load.json('http://x') YIELD value RETURN value",
        "CALL apoc\\u002Eload.json('http://x') YIELD value RETURN value",
        "MATCH (n) WITH n AS `y`SET y.p = 1 RETURN y",
    ):
        assert not runtime.is_safe_neo4j_read(escape), escape
    for schema_call in ("CALL apoc.meta.schema()", "CALL apoc.meta.data() YIELD label, property RETURN label, property"):
        assert runtime.is_safe_neo4j_read(schema_call), schema_call
    # A MATCH statement ends in RETURN, so it's wrapped with a server-side LIMIT.
    assert runtime.bounded_neo4j_cypher("MATCH (n) RETURN n") == (
        "CALL {\nMATCH (n) RETURN n\n}\nRETURN *\nLIMIT $atlas_limit"
    )
    # A standalone procedure call is passed through UNWRAPPED — wrapping it in a
    # CALL {} subquery is invalid Cypher (no YIELD/RETURN) and broke the schema
    # tools 100%; the row cap is enforced by result.fetch() at the Python layer.
    assert runtime.bounded_neo4j_cypher("CALL db.labels()") == "CALL db.labels()"

    assert runtime.clamp_limit("1000", default=5, maximum=20) == 20
    assert runtime.clamp_limit("-1", default=5, maximum=20) == 5
    assert runtime.clamp_limit("abc", default=5, maximum=20) == 5


def test_mcp_postgres_capability_discloses_scoped_read_role_limits() -> None:
    compose_env = _compose()["services"]["mcp-servers"]["environment"]
    runtime = _runtime_module()

    capability = next(
        row
        for row in _manifest()["capabilities"]
        if row["name"] == "Tenant-scoped Postgres reads"
    )
    assert (
        compose_env["MCP_POSTGRES_DB_USER"],
        runtime.is_safe_postgres_read(
            "SELECT email, encrypted_password FROM auth.users"
        ),
        (capability["status"], capability["verification"]),
    ) == (
        "${MCP_POSTGRES_DB_USER:?MCP_POSTGRES_DB_USER is required}",
        True,
        ("partial", "tested"),
    )
    note = capability["note"]
    _assert_contains(note, (
        "dedicated read-only login",
        "without object ownership or BYPASSRLS",
        "SELECT/WITH/SHOW/EXPLAIN",
        "no schema, table, or column allowlist or redaction",
        "minus a credential deny list",
        "operator-scoped rather than tenant-scoped",
    ))


def test_mcp_database_guardrails_disclose_accepted_privileged_side_effects() -> None:
    runtime = _runtime_module()
    neo4j_env = yaml.safe_load(NEO4J_COMPOSE.read_text())["services"][
        "neo4j-graph-db"
    ]["environment"]

    sql_results = tuple(runtime.is_safe_postgres_read(sql) for sql in (
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_terminate_backend(1234)",
    ))
    cyphers = (
        'CALL db.createLabel("AtlasOwned")',
        "CALL db.checkpoint()",
    )
    cypher_results = tuple(
        (runtime.is_safe_neo4j_read(cypher), runtime.bounded_neo4j_cypher(cypher))
        for cypher in cyphers
    )

    capabilities = {row["name"]: row for row in _manifest()["capabilities"]}
    guardrail = capabilities["Database query guardrails"]
    prevention = capabilities["Write and administration prevention"]
    assert (
        sql_results,
        cypher_results,
        neo4j_env["NEO4J_dbms_security_procedures_unrestricted"],
        (guardrail["status"], guardrail["verification"]),
        "block common direct mutation syntax" in guardrail["note"],
        "do not prevent privileged function or procedure side effects"
        in guardrail["note"],
        (prevention["status"], prevention["verification"]),
    ) == (
        (True, True),
        ((False, cyphers[0]), (False, cyphers[1])),
        "apoc.*",
        ("partial", "tested"),
        True,
        True,
        ("partial", "tested"),
    )
    # Inline-code formatting does not change the disclosed capability limits.
    _assert_contains(prevention["note"].replace("`", ""), (
        "no dedicated write or administration tool",
        "SELECT functions",
        "six named read-only db.* procedures",
        "argument-free apoc.meta.* calls",
        "restricted atlas_mcp Postgres login",
    ))


@pytest.mark.parametrize("cypher", [
    "CALL db.checkpoint()",
    'CALL db.createLabel("x")',
    "MATCH (n) CALL db.checkpoint() RETURN n",
    "CALL db.labels() YIELD label CALL db.checkpoint()",
    "CALL `db`.`checkpoint`()",
    "CALL db . checkpoint()",
    "CALL db.info()",
    "CALL db.clearQueryCaches()",
    "CALL db.stats.clear()",
    "MATCH (n) CALL/**/db.clearQueryCaches() RETURN n",
    "MATCH (n) CALL { CALL db.clearQueryCaches() } RETURN n",
])
def test_neo4j_read_guard_rejects_procedures_outside_the_allowlist(cypher) -> None:
    """#2312: the tool holds the Neo4j admin login, so only named procedures run."""
    assert not _runtime_module().is_safe_neo4j_read(cypher)


@pytest.mark.parametrize("cypher", [
    "CALL db.labels() YIELD label RETURN label",
    "CALL db.relationshipTypes()",
    "CALL db.propertyKeys()",
    "CALL db.schema.visualization()",
    "CALL db.schema.nodeTypeProperties()",
    "CALL db.schema.relTypeProperties()",
    "MATCH (n) CALL { WITH n RETURN 1 AS one } RETURN n, one",
])
def test_neo4j_read_guard_accepts_the_allowlisted_procedures(cypher) -> None:
    assert _runtime_module().is_safe_neo4j_read(cypher)


def test_mcp_servers_docs_describe_consumers_guardrails_and_deferred_gateways() -> None:
    readme = README.read_text()

    for expected in (
        "MCP_SERVERS_SOURCE=disabled",
        "mcp.localhost",
        "Open WebUI",
        "Hermes",
        "LiteLLM",
        "MetaMCP",
        "Docker MCP Gateway",
        "mcpo",
        "Docling MCP",
        "read-only",
        "consent",
        "credential",
        "namespace",
    ):
        assert expected in readme


def test_mcp_servers_readme_records_the_accepted_trust_boundary() -> None:
    """#1781: the accepted caller boundary has an owner and a review date."""
    readme = README.read_text()

    for expected in (
        "### 6.1. Accepted trust boundary",
        "- Callers:",
        "- Owner:",
        "- Review by: 2027-03-04",
    ):
        assert expected in readme


@pytest.mark.parametrize(
    "sql",
    [
        # `--` inside a literal used to hide the rest from the guard while
        # psycopg's simple protocol ran every statement (COMMIT ends READ ONLY).
        "SELECT '--'; COMMIT; SELECT pg_sleep(1e6)",
        "WITH a AS (SELECT '--'), b AS (DELETE FROM t RETURNING *) SELECT * FROM b",
        "SELECT $$--$$; COMMIT",
        "SELECT '/*'; DROP TABLE t; SELECT '*/'",
        # E'' strings honor backslash escapes; `$` continues an identifier.
        "SELECT E'\\' -- ' ; COMMIT; DROP TABLE t",
        "SELECT 1 AS a$b$, '$b$ -- ', 1; COMMIT; DROP TABLE t",
    ],
)
def test_postgres_guard_is_literal_aware(sql: str) -> None:
    assert _runtime_module().is_safe_postgres_read(sql) is False


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'a--b' AS x FROM t",
        "SELECT 'it''s' /* note */",
        "SELECT 1 -- ok",
        "SELECT E'it\\'s' AS x",
        "SELECT name FROM t WHERE x = 'e' -- note",
        "SELECT /* outer /* nested */ still comment */ 1",
    ],
)
def test_postgres_guard_keeps_literals_and_comments_usable(sql: str) -> None:
    assert _runtime_module().is_safe_postgres_read(sql) is True


def test_cypher_guard_uses_cypher_comment_syntax() -> None:
    module = _runtime_module()
    # `--` is not a Cypher comment, so it must not hide the DELETE.
    assert module.is_safe_neo4j_read(
        "MATCH (n) WITH n, '--' AS x DETACH DELETE n RETURN x"
    ) is False
    assert module.is_safe_neo4j_read("MATCH (n) RETURN n // trailing note") is True
    assert "// trailing" not in module.bounded_neo4j_cypher(
        "MATCH (n) RETURN n // trailing note"
    )


def test_postgres_query_executes_the_text_the_guard_approved(monkeypatch) -> None:
    """If the scanner and PostgreSQL ever disagree about a literal, the run
    must fail as a syntax error rather than execute hidden statements."""
    import types

    module = _runtime_module()
    executed = []

    class Cursor:
        def execute(self, sql, params=None):
            executed.append(sql)

        def fetchmany(self, _n):
            return []

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    class Conn(Cursor):
        def cursor(self):
            return Cursor()

    fake = types.SimpleNamespace(connect=lambda **_kw: Conn())
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", types.SimpleNamespace(dict_row=None))
    monkeypatch.setenv("MCP_POSTGRES_DB_USER", "u")
    monkeypatch.setenv("MCP_POSTGRES_DB_PASSWORD", "p")
    module.postgres_query("SELECT 1 -- trailing note")
    assert "SELECT 1" in executed and not any("--" in sql for sql in executed)


def test_scanner_follows_postgres_comment_rules() -> None:
    module = _runtime_module()
    # Nested block comments close at the matching */, as in PostgreSQL.
    assert module._without_comments("SELECT /* a /* b */ c */ 1") == "SELECT   1"
    # A line comment ends at a bare CR too, so FROM t is not swallowed.
    assert module._without_comments("SELECT 1 --c\rFROM t") == "SELECT 1  \rFROM t"


def test_neo4j_read_retries_unaliased_returns_without_the_limit_wrapper(monkeypatch) -> None:
    """Neo4j rejects `CALL { MATCH (n) RETURN n.name } RETURN *` ("must be
    aliased"); the tool re-runs the plain read, still capped by fetch()."""
    import sys
    import types

    monkeypatch.setenv("NEO4J_URI", "bolt://neo4j-graph-db:7687")

    runs = []

    class Record:
        def data(self):
            return {"n.name": "x"}

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def run(self, query, **params):
            runs.append(query.text)
            if query.text.startswith("CALL {"):
                raise RuntimeError("Expression in CALL { RETURN ... } must be aliased (use AS)")
            return types.SimpleNamespace(fetch=lambda n: [Record()] * min(n, 2))

    class Query:
        def __init__(self, text, timeout=None):
            self.text = text

    driver = types.SimpleNamespace(session=lambda **_kw: Session(), close=lambda: None)
    monkeypatch.setitem(sys.modules, "neo4j", types.SimpleNamespace(
        READ_ACCESS="READ", Query=Query,
        GraphDatabase=types.SimpleNamespace(driver=lambda *_a, **_kw: driver),
    ))
    runtime = _runtime_module()

    out = runtime.neo4j_read_cypher("MATCH (n) RETURN n.name", limit=5)

    assert out["rows"] == [{"n.name": "x"}, {"n.name": "x"}]
    assert runs[0].startswith("CALL {") and runs[1] == "MATCH (n) RETURN n.name"


def test_query_rows_are_made_json_safe():
    # neo4j.time values and non-UTF-8 bytea failed the whole tool call.
    runtime = _runtime_module()

    class DateTime:
        def iso_format(self):
            return "2026-10-05T12:00:00Z"

    class Duration(tuple):  # neo4j Duration/Point subclass tuple
        def iso_format(self):
            return "P2DT5S"

    rows = runtime._json_safe([{"d": DateTime(), "b": memoryview(b"\xff\xfe"), "n": [1, "x"],
                                "p": Duration((0, 2, 5, 0))}])
    assert rows == [{"d": "2026-10-05T12:00:00Z", "b": "\\xfffe", "n": [1, "x"], "p": "P2DT5S"}]



def test_neo4j_tool_names_a_disabled_graph_database(monkeypatch):
    # compose passes NEO4J_URI blank when Neo4j is disabled; the driver
    # raised a cryptic "URI scheme '' is not supported".
    runtime = _runtime_module()
    monkeypatch.setenv("NEO4J_URI", "")
    import pytest

    with pytest.raises(ValueError, match="not configured"):
        runtime.neo4j_read_cypher("MATCH (n) RETURN n LIMIT 1")
