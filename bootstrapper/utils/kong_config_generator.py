"""
Dynamic Kong Configuration Generator

Generates Kong API Gateway configuration based on SOURCE values from environment.
Replaces static kong.yml/kong-local.yml with dynamic service routing.
"""

import math
import yaml
import socket
import re
from typing import Dict, Any, List, Optional
from pathlib import Path
from urllib.parse import urlparse

from core.config_parser import DEFAULT_BASE_PORT
from core.plugin_manifest import KONG_ROUTE_FIELDS
from utils.atomic_write import atomic_replace_text


def _lua_long_string(value: str) -> str:
    """Embed text in a Lua long-bracket string.

    Kong's pre-function plugin runs under Lua 5.1, whose quoted strings do
    not understand JSON-style ``\\u003c`` escapes. Long-bracket strings keep
    generated HTML literal and avoid per-character escaping drift.
    """
    for delimiter_width in range(1, 8):
        equals = "=" * delimiter_width
        close = f"]{equals}]"
        if close not in value:
            return f"[{equals}[{value}]{equals}]"
    raise ValueError("could not find a safe Lua long-string delimiter")


def _has_basic_auth(holder: Dict[str, Any]) -> bool:
    return any(p.get('name') == 'basic-auth' for p in holder.get('plugins') or [])


def _dashboard_basic_auth() -> Dict[str, Any]:
    """The dashboard-user basic-auth plugin, credentials stripped upstream.

    Without hide_credentials Kong forwarded the dashboard pair to the app
    (#1387). Kong clears only the header the pair came in, so an app's own
    Authorization survives when the client sends the pair as
    Proxy-Authorization. A fresh dict per call keeps YAML free of anchors.
    """
    return {'name': 'basic-auth', 'config': {'hide_credentials': True}}


def is_host_alias_route(route: Dict[str, Any]) -> bool:
    """True for a route that owns a whole host (no paths, or only the root).

    The Supabase API routes carry a host allowlist too (#1382), but they are
    path-scoped: ``localhost`` stays the root dashboard's host."""
    return bool(route.get('hosts')) and all(
        path in ('/', '/$') for path in route.get('paths') or ['/']
    )


def _served_hosts(services: list[Dict[str, Any]]) -> frozenset[str]:
    """Every host that some route of these services names."""
    return frozenset(
        host
        for service in services
        for route in service.get('routes') or []
        for host in route.get('hosts') or []
    )


def _basic_auth_hosts(services: list[Dict[str, Any]]) -> frozenset[str]:
    """Hosts whose route or service requires the dashboard-user basic-auth."""
    hosts: set[str] = set()
    for service in services:
        for route in service.get('routes') or []:
            if is_host_alias_route(route) and (_has_basic_auth(service) or _has_basic_auth(route)):
                hosts.update(route['hosts'])
    return frozenset(hosts)



# A path separator as Kong sees it: Kong keeps an encoded slash, and Go
# upstreams (Prometheus, MinIO) decode it back to '/' before routing, so a
# blocked path must match either form (#1386). '%' is written \x25 because
# Kong rejects a raw '%' that is not valid percent-encoding in a route path.
# No '~' prefix: this file is _format_version 2.1, where Kong recognises a
# regex path by its characters (as the root dashboard's '/$').
_ANY_SLASH = r'(?:/|\x252[Ff])+'


# Kong rejects the whole declarative config above this (2^31 - 2 ms).
_KONG_MAX_TIMEOUT_MS = 2**31 - 2


def _positive_seconds(raw: object, default: str) -> float:
    """float(raw), as the workers read it; the default when the value does
    not parse, is not finite or is not positive."""
    try:
        seconds = float(str(raw or default).strip())
    except ValueError:
        seconds = float(default)
    if not math.isfinite(seconds) or seconds <= 0:
        seconds = float(default)
    return seconds


def _bake_timeout_ms(raw: object, default: str = "600") -> int:
    """Kong timeout for the asset-baker route: the worker's own
    float(ASSET_BAKER_TIMEOUT_SECONDS) + 30 s, capped below Kong's 2^31 ms
    limit (a larger value would stop the whole declarative config loading)."""
    return int(min((_positive_seconds(raw, default) + 30) * 1000, _KONG_MAX_TIMEOUT_MS))


def _asset_worker_timeout_ms(raw: object, default: str = "300") -> int:
    """Kong timeout for the asset-worker route: inspect, validate and optimize
    each get float(ASSET_WORKER_TIMEOUT_SECONDS), so 3 x that + 60 s,
    capped below Kong's 2^31 ms limit like the baker's."""
    return int(min((3 * _positive_seconds(raw, default) + 60) * 1000, _KONG_MAX_TIMEOUT_MS))

def _is_bare_origin(parsed) -> bool:
    """scheme://host with no path, query, fragment or userinfo; browsers send
    neither userinfo nor non-punycode hosts."""
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    if parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        return False
    return not (parsed.username or parsed.password) and parsed.hostname.isascii()


def _canonical_origin(entry: str) -> Optional[str]:
    """The browser's form of an origin (lowercase, no path or default port),
    or None for anything that is not one exact scheme://host[:port]."""
    parsed = urlparse(entry.lower())
    if not _is_bare_origin(parsed) or '*' in entry:
        return None
    try:
        port = parsed.port
    except ValueError:  # out-of-range or non-numeric port
        return None
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    if port is None or (parsed.scheme, port) in (('http', 80), ('https', 443)):
        return f"{parsed.scheme}://{host}"
    return f"{parsed.scheme}://{host}:{port}"


class KongConfigGenerator:
    """Generates dynamic Kong configuration based on SOURCE values."""
    
    def __init__(self, config_parser):
        """
        Initialize Kong configuration generator.
        
        Args:
            config_parser: ConfigParser instance for accessing environment values
        """
        self.config_parser = config_parser
        self.env_vars = {}
        # Per-plugin Kong auth overrides derived from plugin.yml manifests (#402):
        # an ordered list of (route_prefix, mode) where mode is 'open' or
        # 'key-auth'. Empty (the default and the base-Atlas case) → the backend
        # route is emitted exactly as before, so there is no drift.
        self.plugin_route_auth: list[tuple[str, str]] = []
        # Ordered (plugin_name, route_prefix, explicit timeout mapping) entries
        # derived from plugin.yml. Kong timeouts are service-scoped, so each
        # entry is emitted as a dedicated backend service (#974).
        self.plugin_route_timeouts: list[tuple[str, str, dict[str, int]]] = []

    def load_environment_variables(self):
        """Load current environment variables from .env file."""
        self.env_vars = self.config_parser.parse_env_file()
    
    def get_env_value(self, key: str, default: str = "") -> str:
        """
        Get environment variable value.
        
        Args:
            key: Environment variable key
            default: Default value if key not found
            
        Returns:
            str: Environment variable value
        """
        return self.env_vars.get(key, default)

    def _localhost_url(self, port_var: str, default_port) -> str:
        """Build a localhost-source upstream URL from a PORT env var.

        Returns ``http://host.docker.internal:<port>/`` where <port> is
        the value of ``port_var`` in .env if set, else ``default_port``.
        Centralized helper so all the localhost routes share one
        substitution path — drift between them is the bug class
        docs/CONTRIBUTING-services.md §14.2 warns against.
        """
        port = self.get_env_value(port_var) or str(default_port)
        return f"http://host.docker.internal:{port}/"

    def check_localhost_service(self, host: str, port: int, service_name: str) -> bool:
        """
        Check if a localhost service is available before adding to Kong configuration.
        
        Args:
            host: Host address (e.g., 'localhost', '127.0.0.1')
            port: Port number to check
            service_name: Service name for logging
            
        Returns:
            bool: True if service is reachable, False otherwise
        """
        try:
            with socket.create_connection((host, port), timeout=2):
                return True
        except (socket.error, socket.timeout):
            print(f"⚠️  {service_name} localhost service not reachable on {host}:{port}")
            print("    Kong route will be created but may fail until service is started")
            return False
    
    def generate_kong_config(self) -> Dict[str, Any]:
        """
        Generate complete Kong configuration based on current SOURCE values.
        
        Returns:
            dict: Complete Kong configuration
        """
        # Load current environment
        self.load_environment_variables()
        
        # Base configuration structure
        config = {
            '_format_version': '2.1',
            '_transform': True,
            'consumers': self.get_consumers(),
            'services': self._with_local_cors(
                self._with_default_timeouts(self._with_long_running_timeouts(self.get_all_services())),
                self._cors_origins()
            ),
            # Global Prometheus plugin — exposes /metrics on Kong's Status
            # API (port 8100). Prometheus's observability bundle scrapes it
            # at `kong-api-gateway:8100/metrics`. The plugin is harmless when Prom isn't
            # running; the endpoint just sits unscraped. See the
            # observability bundle spec for the broader scrape topology.
            'plugins': [
                {
                    'name': 'prometheus',
                    'config': {
                        'status_code_metrics': True,
                        'latency_metrics': True,
                        'bandwidth_metrics': True,
                        'upstream_health_metrics': True,
                        'per_consumer': False,
                    },
                },
            ],
        }

        return config
    
    def get_consumers(self) -> List[Dict[str, Any]]:
        """Get Kong consumers configuration.

        Two gotchas worth knowing:

        * **No ``${VAR}`` substitution in Kong DB-less declarative
          config.** The YAML loaded via ``KONG_DECLARATIVE_CONFIG`` is
          taken literally — a value of ``${DASHBOARD_USERNAME}`` becomes
          the literal credential string, not the env value. Resolve the
          credential strings HERE (from .env) before writing the YAML.
        * **ACL plugin checks group membership, not consumer username.**
          A route guarded by ``acl: { allow: [dashboard_user] }`` lets
          through any consumer that belongs to the ``dashboard_user``
          group — NOT the consumer named ``dashboard_user``. The
          consumer must carry an explicit ``acls: [{group: ...}]``
          entry; otherwise basic-auth passes but ACL returns 403.
        """
        # Read from the already-parsed .env snapshot — these values
        # land in the YAML as literal strings; Kong reads them straight
        # into its basic-auth credentials table on startup.
        # An empty username would make Kong reject the whole declarative
        # config (every route down), so fall back to the default account name.
        dashboard_username = self.get_env_value('DASHBOARD_USERNAME', 'kong_admin') or 'kong_admin'
        dashboard_password = self.get_env_value('DASHBOARD_PASSWORD', 'kong_password')
        consumers = [
            {
                'username': 'dashboard_user',
                'basicauth_credentials': [
                    {
                        'username': dashboard_username,
                        'password': dashboard_password,
                    }
                ],
                'acls': [
                    {'group': 'dashboard_user'},
                ],
            }
        ]

        supabase_consumers = self._supabase_key_auth_consumers()
        consumers.extend(supabase_consumers)

        if self._backend_uses_key_auth():
            consumers.append(self._backend_key_auth_consumer(supabase_consumers))
        return consumers

    def _backend_key_auth_consumer(
        self, supabase_consumers: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """The ``backend_api_user`` consumer holding ``BACKEND_KONG_API_KEY``.

        The key must differ from both Supabase keys. A duplicate key-auth
        credential makes Kong reject the whole declarative file, taking the
        entire gateway down. Skipping the backend consumer is no fix either:
        the Supabase consumer holding that key lacks the ``backend_api``
        group, so the backend gate would answer 403.
        """
        backend_api_key = self.get_env_value('BACKEND_KONG_API_KEY', '')
        if not backend_api_key:
            raise ValueError(
                "BACKEND_KONG_AUTH=key-auth requires BACKEND_KONG_API_KEY"
            )
        supabase_keys = {c['keyauth_credentials'][0]['key'] for c in supabase_consumers}
        if backend_api_key.strip() in supabase_keys:
            raise ValueError(
                "BACKEND_KONG_API_KEY must differ from SUPABASE_ANON_KEY "
                "and SUPABASE_SERVICE_KEY"
            )
        return {
            'username': 'backend_api_user',
            'keyauth_credentials': [
                {'key': backend_api_key},
            ],
            'acls': [
                {'group': 'backend_api'},
            ],
        }

    #: Supabase consumers, mirroring upstream Supabase's own `kong.yml`.
    _SUPABASE_KEY_CONSUMERS = (
        ('anon', 'SUPABASE_ANON_KEY', 'anon'),
        ('service_role', 'SUPABASE_SERVICE_KEY', 'admin'),
    )
    #: ACL groups the key-auth Supabase services admit, as upstream Supabase's
    #: kong.yml. Any other key-auth consumer (backend_api_user) is refused, so
    #: BACKEND_KONG_API_KEY no longer passes as the anon key (#1382).
    _SUPABASE_ACL_GROUPS = ['anon', 'admin']
    #: Hosts the Supabase path routes answer on: the browser and host clients,
    #: the in-network gateway name, and containers reaching Kong through the
    #: host. KONG_SUPABASE_EXTRA_HOSTS adds more (tunnel hostnames) (#1382).
    _SUPABASE_HOSTS = ['localhost', '127.0.0.1', 'kong-api-gateway', 'host.docker.internal']

    def _supabase_key_auth_consumers(self) -> List[Dict[str, Any]]:
        """Consumers holding the Supabase API keys.

        Without these, the whole Supabase surface is unreachable through Kong.
        Five services here (`auth-v1`, `rest-v1`, `graphql-v1`,
        `realtime-v1-rest`, `storage-v1`) enforce `key-auth` with no
        `anonymous` fallthrough, and DB-less Kong has no admin API — so this
        declarative file is the ONLY place a credential can come from. With
        zero `keyauth_credentials`, every request to /rest/v1/, /auth/v1/,
        /storage/v1/, /graphql/v1 and /realtime/v1/api/ returned 401,
        including one carrying the correct `SUPABASE_ANON_KEY`.

        Verified against kong:3.9.3 — before: the correct key and a wrong key
        were both `401 Unauthorized`, indistinguishable. After: the correct key
        reaches the upstream, a wrong key is 401, and no key is
        "No API key found in request".

        Emitted only for keys that are actually set. A fresh `.env` has them
        blank, but `generate_supabase_keys` fills them in before Kong's config
        is regenerated, which happens on every start.
        """
        seen: set = set()
        consumers: List[Dict[str, Any]] = []
        for username, var, group in self._SUPABASE_KEY_CONSUMERS:
            key = (self.get_env_value(var, '') or '').strip()
            if not key or key in seen:
                # A duplicate key would make Kong reject the whole
                # declarative file, taking the entire gateway down.
                continue
            seen.add(key)
            consumers.append({
                'username': username,
                'keyauth_credentials': [{'key': key}],
                'acls': [{'group': group}],
            })
        return consumers

    def _backend_kong_auth_mode(self) -> str:
        mode = (self.get_env_value('BACKEND_KONG_AUTH', 'disabled') or 'disabled').strip().lower()
        if mode not in ('disabled', 'key-auth'):
            raise ValueError(
                "BACKEND_KONG_AUTH must be one of: disabled, key-auth"
            )
        return mode
    
    # Browser origins allowed through Kong's CORS: any *.localhost /
    # localhost / 127.0.0.1 page on any port (plus KONG_CORS_EXTRA_ORIGINS).
    # A bare `cors` plugin answers `*`, so any website the operator visits
    # could read responses from, and send preflighted requests to, the
    # no-login services (Weaviate, LightRAG, ComfyUI, ...).
    _LOCAL_CORS_ORIGINS = [
        r"https?://([a-z0-9-]+\.)*localhost(:[0-9]+)?",
        r"https?://127\.0\.0\.1(:[0-9]+)?",
    ]

    def _cors_origins(self) -> List[str]:
        """Local origins plus any exact KONG_CORS_EXTRA_ORIGINS."""
        extra = (self.get_env_value('KONG_CORS_EXTRA_ORIGINS') or '').split(',')
        origins = list(self._LOCAL_CORS_ORIGINS)
        for entry in (item.strip() for item in extra):
            origin = _canonical_origin(entry) if entry else None
            if origin:
                origins.append(re.escape(origin))
            elif entry:
                print(f"WARNING: ignoring KONG_CORS_EXTRA_ORIGINS entry {entry!r} "
                      "(expected scheme://host[:port], no wildcard or path)")
        return origins

    @classmethod
    def _with_local_cors(
        cls, services: List[Dict[str, Any]], origins: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Scope every `cors` plugin without explicit origins to ``origins``
        (default: local browser origins)."""
        origins = list(origins or cls._LOCAL_CORS_ORIGINS)
        for service in services:
            cls._scope_cors(service.get('plugins') or [], origins)
            for route in service.get('routes') or []:
                cls._scope_cors(route.get('plugins') or [], origins)
        return services

    @staticmethod
    def _scope_cors(plugins: List[Dict[str, Any]], origins: List[str]) -> None:
        for index, plugin in enumerate(plugins):
            config = plugin.get('config') or {}
            if plugin.get('name') == 'cors' and 'origins' not in config:
                # New dict: generators may share plugin literals.
                plugins[index] = {**plugin, 'config': {**config, 'origins': list(origins)}}

    def _with_long_running_timeouts(self, services: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Services whose single synchronous request can outlast the 300 s
        default: a Docling conversion (up to DOCLING_INFERENCE_TIMEOUT_SECONDS),
        the backend calls that wait on it or on ComfyUI (per-request timeout
        up to 3600 s), and non-streaming LLM completions. Kong otherwise
        answered 504 while the upstream kept working (and, for Docling, held
        its only conversion slot)."""
        docling_ms = _bake_timeout_ms(
            self.get_env_value("DOCLING_INFERENCE_TIMEOUT_SECONDS", "900"), default="900"
        )
        backend_ms = min(max(3630000, docling_ms + 30000), _KONG_MAX_TIMEOUT_MS)
        long_ms = {
            'docling-api': docling_ms,
            'backend-api': backend_ms,
            'litellm-gateway': 630000,
            'ollama-api': 630000,
        }
        for service in services:
            name = service.get('name') or ''
            # Per-plugin backend services keep what the plugin declares and
            # otherwise get the backend's long value, like the catch-all.
            timeout = backend_ms if name.startswith('backend-api-plugin-') else long_ms.get(name)
            if timeout:
                service.setdefault('read_timeout', timeout)
                service.setdefault('write_timeout', timeout)
        return services

    @staticmethod
    def _with_default_timeouts(services: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Give every service the gateway's intended 300s read/write timeout.

        Kong 3.x has no global proxy-timeout setting (KONG_PROXY_READ_TIMEOUT
        was silently ignored), so its 60s per-service default cut off slow
        non-streaming LLM calls and idle streams/WebSockets. A service that
        declares its own timeouts keeps them.
        """
        for service in services:
            service.setdefault('read_timeout', 300000)
            service.setdefault('write_timeout', 300000)
        return services

    def get_all_services(self) -> List[Dict[str, Any]]:
        """
        Get all Kong services based on current SOURCE configurations.

        Returns:
            list: List of Kong service configurations
        """
        services = []

        # Always-containerized Supabase services
        services.extend(self.get_supabase_services())

        # SOURCE-configurable services
        comfyui_service = self.generate_comfyui_service()
        if comfyui_service:
            services.append(comfyui_service)

        n8n_service = self.generate_n8n_service()
        if n8n_service:
            services.append(n8n_service)

        searxng_service = self.generate_searxng_service()
        if searxng_service:
            services.append(searxng_service)

        mcp_servers_service = self.generate_mcp_servers_service()
        if mcp_servers_service:
            services.append(mcp_servers_service)

        jupyterhub_service = self.generate_jupyterhub_service()
        if jupyterhub_service:
            services.append(jupyterhub_service)

        openclaw_service = self.generate_openclaw_service()
        if openclaw_service:
            services.append(openclaw_service)

        hermes_service = self.generate_hermes_service()
        if hermes_service:
            services.append(hermes_service)

        tei_reranker_service = self.generate_tei_reranker_service()
        if tei_reranker_service:
            services.append(tei_reranker_service)

        lightrag_service = self.generate_lightrag_service()
        if lightrag_service:
            services.append(lightrag_service)

        asset_worker_service = self.generate_asset_worker_service()
        if asset_worker_service:
            services.append(asset_worker_service)

        asset_baker_service = self.generate_asset_baker_service()
        if asset_baker_service:
            services.append(asset_baker_service)

        minio_service = self.generate_minio_service()
        if minio_service:
            services.append(minio_service)

        minio_s3_service = self.generate_minio_s3_service()
        if minio_s3_service:
            services.append(minio_s3_service)

        trino_service = self.generate_trino_service()
        if trino_service:
            services.append(trino_service)

        redpanda_service = self.generate_redpanda_service()
        if redpanda_service:
            services.append(redpanda_service)

        ray_service = self.generate_ray_service()
        if ray_service:
            services.append(ray_service)

        prometheus_service = self.generate_prometheus_service()
        if prometheus_service:
            services.append(prometheus_service)

        grafana_service = self.generate_grafana_service()
        if grafana_service:
            services.append(grafana_service)

        langfuse_service = self.generate_langfuse_service()
        if langfuse_service:
            services.append(langfuse_service)

        trueforge_service = self.generate_trueforge_service()
        if trueforge_service:
            services.append(trueforge_service)

        mlflow_service = self.generate_mlflow_service()
        if mlflow_service:
            services.append(mlflow_service)

        label_studio_service = self.generate_label_studio_service()
        if label_studio_service:
            services.append(label_studio_service)

        verba_service = self.generate_verba_service()
        if verba_service:
            services.append(verba_service)

        crawl4ai_service = self.generate_crawl4ai_service()
        if crawl4ai_service:
            services.append(crawl4ai_service)

        tika_service = self.generate_tika_service()
        if tika_service:
            services.append(tika_service)

        services.extend(self.generate_llm_graph_builder_services())

        flower_service = self.generate_flower_service()
        if flower_service:
            services.append(flower_service)

        spark_master_service = self.generate_spark_master_service()
        if spark_master_service:
            services.append(spark_master_service)

        spark_history_service = self.generate_spark_history_service()
        if spark_history_service:
            services.append(spark_history_service)

        airflow_service = self.generate_airflow_service()
        if airflow_service:
            services.append(airflow_service)

        # Always-containerized adaptive services
        services.extend(self.get_adaptive_services())

        # Alias-only routes for services that didn't previously have a
        # Kong route (Neo4j Browser, Weaviate, Ollama, Doc Processor,
        # LDR, STT, TTS). Without these, the dashboard catch-all used
        # to swallow every unaliased `*.localhost` request.
        services.extend(self.get_alias_only_services())

        # Consumer-declared routes come last, so they cannot take a built-in host.
        services.extend(self.generate_consumer_gateway_services(services))

        # Atlas product entrypoint at http://localhost:${KONG_HTTP_PORT}/,
        # emitted first as before. It is BUILT last so its per-card auth note
        # reads which hosts these routes actually gate with the dashboard-user
        # basic-auth, instead of a hand-kept list that drifted (#1189).
        return [
            self.generate_atlas_root_dashboard_service(
                basic_auth_hosts=_basic_auth_hosts(services),
            ),
            *services,
        ]

    def generate_atlas_root_dashboard_service(
        self, basic_auth_hosts: frozenset[str] = frozenset(),
    ) -> Dict[str, Any]:
        """Serve the generated Atlas service directory at bare Kong root."""
        from utils.atlas_dashboard import build_dashboard_model, render_dashboard_html

        html = render_dashboard_html(build_dashboard_model(
            self.config_parser,
            track_key=getattr(self, "track_key", None),
            overridden_services=getattr(self, "overridden_services", frozenset()),
            hosts_configured=self._hosts_look_configured(),
            basic_auth_hosts=basic_auth_hosts,
        ))
        lua_html = _lua_long_string(html)
        return {
            'name': 'atlas-root-dashboard',
            # The route's pre-function exits before proxying. Kong's
            # declarative schema still requires a URL, so point at a
            # loopback discard target that should never be reached.
            'url': 'http://127.0.0.1:1/',
            'routes': [
                {
                    'name': 'atlas-root-dashboard-root',
                    'strip_path': False,
                    # EXACT root only. A prefix path of '/' combined with a
                    # host gives this route two matching criteria, which
                    # outranks the Supabase routes that match on path alone —
                    # regardless of how much longer their prefix is. Every
                    # /rest/v1/, /auth/v1/, /storage/v1/, /graphql/v1 and
                    # /pg/ request to host `localhost` was answered with 200
                    # and this dashboard's HTML instead of being proxied.
                    # Worse than a 404: clients saw a success status carrying
                    # HTML.
                    #
                    # This file declares `_format_version: 2.1`, where the
                    # Kong 3.x `~` regex prefix is NOT valid — Kong refuses to
                    # boot on it ("should start with: / (fixed path)"). Under
                    # 2.x semantics a path containing regex metacharacters is
                    # itself the regex, matched ANCHORED at the start, so `/$`
                    # means exactly the root and nothing below it.
                    'paths': ['/$'],
                    'hosts': ['localhost'],
                    'plugins': [
                        {
                            'name': 'pre-function',
                            'config': {
                                'access': [
                                    'return kong.response.exit(200, '
                                    f'{lua_html}, '
                                    '{ ["Content-Type"] = "text/html; charset=utf-8" })'
                                ]
                            },
                        },
                    ],
                },
            ],
            'plugins': [{'name': 'cors'}],
        }

    def _hosts_look_configured(self) -> bool:
        """Best-effort check for wildcard localhost host entries."""
        try:
            hosts_text = Path("/etc/hosts").read_text(encoding="utf-8")
        except OSError:
            return False
        needed = {"supabase-studio.localhost", "chat.localhost", "api.localhost"}
        present = set()
        for line in hosts_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            present.update(parts[1:])
        return bool(needed & present)

    # Streaming LLM upstreams. Kong buffers each route's response, which
    # batches SSE tokens, unless the route sets response_buffering: false.
    _UNBUFFERED_ALIAS_SERVICES = frozenset({"ollama-api"})

    def generate_consumer_gateway_services(
        self, built: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Kong routes for the consumer manifests' ``gateway_routes`` (#2164).

        Every route carries the dashboard-user basic-auth and ACL; a manifest
        has no way to drop them."""
        taken = _served_hosts(built)
        services = []
        for route in self.config_parser.load_consumer_config().gateway_routes:
            if route.host in taken:
                raise ValueError(
                    f"gateway_routes name {route.name!r} is taken: Kong already serves {route.host}"
                )
            services.append({
                'name': f'consumer-{route.name}',
                'url': f'http://{route.upstream_host}:{route.upstream_port}/',
                'routes': [
                    {
                        'name': f'consumer-{route.name}-all',
                        'strip_path': False,
                        'preserve_host': True,
                        'hosts': [route.host],
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    _dashboard_basic_auth(),
                    {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
                ],
            })
        return services

    def get_alias_only_services(self) -> List[Dict[str, Any]]:
        """Kong routes for the 7 aliases added in the topology rework
        that lacked dedicated routing logic before.

        Each entry maps an alias hostname to a URL.  When the source is
        a container build, the URL targets the internal docker hostname.
        When the source is ``*-localhost``, we still emit a Kong route —
        the alias remains a useful single-entry-point, and Kong proxies
        through ``host.docker.internal`` to the user's host port.

        ``disabled`` (and unrecognised) sources get no route.

        STT and TTS engines vary (parakeet / speaches / chatterbox /
        whisper-cpp); the container name (and the localhost port) is
        derived from the source-id prefix.
        """
        # Localhost-mode URLs are built via ``_localhost_url`` which reads
        # each service's ``<SVC>_LOCALHOST_PORT`` env var (with the
        # manifest's default-port as fallback). Compose's runtime_sc reads
        # the same PORT var, so Kong and the in-container consumers stay
        # in sync — closing the symmetry gap
        # docs/CONTRIBUTING-services.md §14.2 warns against.
        rows: List[tuple] = [
            # (alias, service_name, source_var,
            #  container_url_factory, localhost_url_factory)
            (
                "graph.localhost", "neo4j-browser",
                "NEO4J_GRAPH_DB_SOURCE",
                lambda _src: "http://neo4j-graph-db:7474/",
                lambda _src: self._localhost_url("NEO4J_LOCALHOST_HTTP_PORT", "7474"),
            ),
            (
                "weaviate.localhost", "weaviate-api",
                "WEAVIATE_SOURCE",
                lambda _src: "http://weaviate:8080/",
                lambda _src: self._localhost_url("WEAVIATE_LOCALHOST_PORT", "8080"),
            ),
            (
                "ollama.localhost", "ollama-api",
                "LLM_PROVIDER_SOURCE",
                lambda src: (
                    "http://ollama:11434/"
                    if src and src.startswith("ollama-container")
                    else None
                ),
                # ollama-localhost only.
                lambda src: (
                    self._localhost_url("OLLAMA_LOCALHOST_PORT", "11434")
                    if src == "ollama-localhost" else None
                ),
            ),
            (
                "docling.localhost", "docling-api",
                "DOC_PROCESSOR_SOURCE",
                lambda _src: "http://docling-gpu:8000/",
                lambda _src: self._localhost_url("DOCLING_LOCALHOST_PORT", "18159"),
            ),
            (
                "research.localhost", "research-api",
                "LOCAL_DEEP_RESEARCHER_SOURCE",
                lambda _src: "http://local-deep-researcher:2024/",
                # No localhost source variant defined; the factory is
                # unreachable in practice. Returning None keeps the row
                # skippable if a future manifest adds one without a URL.
                lambda _src: None,
            ),
            (
                "jenkins.localhost", "jenkins",
                "JENKINS_SOURCE",
                lambda _src: "http://jenkins:8080/",
                lambda _src: None,
            ),
            (
                "stt.localhost", "stt-api",
                "STT_PROVIDER_SOURCE",
                self._stt_container_url,
                self._stt_localhost_url,
            ),
            (
                "tts.localhost", "tts-api",
                "TTS_PROVIDER_SOURCE",
                self._tts_container_url,
                self._tts_localhost_url,
            ),
        ]
        services: List[Dict[str, Any]] = []
        for alias, service_name, source_var, container_url_for, localhost_url_for in rows:
            source = (self.get_env_value(source_var) or "").strip()
            if not source or source == "disabled":
                continue
            if "external" in source:
                # external sources point at a remote URL outside our
                # control; no useful Kong route to add here.
                continue
            if "localhost" in source:
                url = localhost_url_for(source)
            else:
                url = container_url_for(source)
            if not url:
                # Source not recognized for this alias — skip silently.
                continue
            route = {
                "name": f"{service_name}-all",
                "strip_path": False,
                "preserve_host": True,
                "hosts": [alias],
            }
            if service_name in self._UNBUFFERED_ALIAS_SERVICES:
                route["response_buffering"] = False
            services.append({
                "name": service_name,
                "url": url,
                "routes": [route],
                "plugins": [{"name": "cors"}],
            })
        return services

    @staticmethod
    def _stt_container_url(source: str) -> Optional[str]:
        """STT engine container varies by source id prefix."""
        if source == "parakeet-container-gpu":
            return "http://parakeet-gpu:8000/"
        if source.startswith("speaches-container"):
            # speaches-container-cpu and speaches-container-gpu both
            # land on the same `speaches` container; the gpu vs cpu
            # split lives in deploy.resources, not in the hostname.
            return "http://speaches:8000/"
        return None

    def _stt_localhost_url(self, source: str) -> Optional[str]:
        """STT host-install URL — engine-specific PORT env var."""
        if source == "parakeet-localhost":
            return self._localhost_url("PARAKEET_LOCALHOST_PORT", "63042")
        if source == "whisper-cpp-localhost":
            return self._localhost_url("WHISPER_CPP_LOCALHOST_PORT", "63042")
        return None

    @staticmethod
    def _tts_container_url(source: str) -> Optional[str]:
        """TTS engine container varies by source id prefix."""
        if source.startswith("speaches-container"):
            return "http://speaches:8000/"
        if source.startswith("chatterbox-container"):
            # Chatterbox upstream listens on 4123 (compose maps the
            # external CHATTERBOX_PORT to container 4123; tts-provider
            # manifest pins TTS_ENDPOINT=http://chatterbox:4123).
            return "http://chatterbox:4123/"
        return None

    def _tts_localhost_url(self, source: str) -> Optional[str]:
        """TTS host-install URL — engine-specific PORT env var."""
        if source == "chatterbox-localhost":
            return self._localhost_url("CHATTERBOX_LOCALHOST_PORT", "63044")
        return None
    
    def get_supabase_services(self) -> List[Dict[str, Any]]:
        """Get Supabase services (always containerized), limited to known
        hosts and, behind key-auth, to the Supabase key consumers (#1382)."""
        return self._restrict_supabase_routes(self._supabase_service_routes())

    #: Tag on the host-allowlisted Supabase API routes, so route audits can
    #: tell them from whole-host aliases.
    SUPABASE_API_ROUTE_TAG = 'atlas-supabase-api'

    def _supabase_hosts(self) -> List[str]:
        hosts = list(self._SUPABASE_HOSTS)
        # The project-prefixed container name, which consumer containers on
        # the Atlas network may use instead of the service name.
        project = (self.get_env_value('PROJECT_NAME') or '').strip().lower()
        if project and re.fullmatch(r"[a-z0-9_.-]+", project):
            hosts.append(f"{project}-kong-api-gateway")
        for entry in (self.get_env_value('KONG_SUPABASE_EXTRA_HOSTS') or '').split(','):
            host = entry.strip().lower()
            if host and re.fullmatch(r"[a-z0-9.-]+", host) and host not in hosts:
                hosts.append(host)
            elif host and host not in hosts:
                print(f"WARNING: ignoring KONG_SUPABASE_EXTRA_HOSTS entry {entry.strip()!r} "
                      "(expected a bare hostname or IPv4 address, no port or scheme)")
        return hosts

    def _restrict_supabase_routes(self, services: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Add the host allowlist to every route without its own ``hosts``
        and an ACL to every service behind key-auth."""
        hosts = self._supabase_hosts()
        acl = {'name': 'acl', 'config': {'allow': list(self._SUPABASE_ACL_GROUPS),
                                         'hide_groups_header': True}}
        for service in services:
            for route in service.get('routes') or []:
                if 'hosts' not in route:
                    route['hosts'] = list(hosts)
                    route['tags'] = [self.SUPABASE_API_ROUTE_TAG]
            plugins = service.get('plugins') or []
            if any(plugin.get('name') == 'key-auth' for plugin in plugins):
                plugins.append(dict(acl, config=dict(acl['config'])))
        return services

    def _supabase_service_routes(self) -> List[Dict[str, Any]]:
        return [
            # Auth services
            {
                'name': 'auth-v1-open',
                'url': 'http://supabase-auth:9999/verify',
                'routes': [
                    {
                        'name': 'auth-v1-open',
                        'strip_path': True,
                        'paths': ['/auth/v1/verify']
                    }
                ],
                'plugins': [{'name': 'cors'}]
            },
            {
                'name': 'auth-v1-open-callback',
                'url': 'http://supabase-auth:9999/callback',
                'routes': [
                    {
                        'name': 'auth-v1-open-callback',
                        'strip_path': True,
                        'paths': ['/auth/v1/callback']
                    }
                ],
                'plugins': [{'name': 'cors'}]
            },
            {
                'name': 'auth-v1-open-authorize',
                'url': 'http://supabase-auth:9999/authorize',
                'routes': [
                    {
                        'name': 'auth-v1-open-authorize',
                        'strip_path': True,
                        'paths': ['/auth/v1/authorize']
                    }
                ],
                'plugins': [{'name': 'cors'}]
            },
            {
                'name': 'auth-v1',
                'url': 'http://supabase-auth:9999/',
                'routes': [
                    {
                        'name': 'auth-v1-all',
                        'strip_path': True,
                        'paths': ['/auth/v1/']
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            # API services
            {
                'name': 'rest-v1',
                'url': 'http://supabase-api:3000/',
                'routes': [
                    {
                        'name': 'rest-v1-all',
                        'strip_path': True,
                        'paths': ['/rest/v1/']
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            {
                'name': 'graphql-v1',
                'url': 'http://supabase-api:3000/rpc/graphql',
                'routes': [
                    {
                        'name': 'graphql-v1-all',
                        'strip_path': True,
                        'paths': ['/graphql/v1']  # canonical pg_graphql URL has no slash
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            # Realtime services
            {
                'name': 'realtime-v1-ws',
                'url': 'http://supabase-realtime:4000/socket',
                'protocol': 'ws',
                'routes': [
                    {
                        'name': 'realtime-v1-ws',
                        'strip_path': True,
                        'paths': ['/realtime/v1/']
                    }
                ],
                # key-auth as on every other Supabase route (and upstream's
                # kong.yml); supabase-js sends `apikey` as a query parameter
                # on the WebSocket URL, which key-auth reads by default.
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            {
                'name': 'realtime-v1-rest',
                'url': 'http://supabase-realtime:4000/api',
                'protocol': 'http',
                'routes': [
                    {
                        'name': 'realtime-v1-rest',
                        'strip_path': True,
                        'paths': ['/realtime/v1/api/']
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            # Storage services
            {
                'name': 'storage-v1',
                'url': 'http://supabase-storage:5000/',
                'routes': [
                    {
                        'name': 'storage-v1-all',
                        'strip_path': True,
                        'paths': ['/storage/v1/']
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    {'name': 'key-auth', 'config': {'key_names': ['apikey']}}
                ]
            },
            # Public and signed object URLs are fetched by <img> tags, links and
            # outside services that cannot send an apikey; Storage itself checks
            # the bucket's public flag or the signed token (upstream Supabase
            # puts no key-auth on storage at all).
            *[
                {
                    'name': f"storage-v1-object-{kind.replace('/', '-')}",
                    'url': f'http://supabase-storage:5000/object/{kind}/',
                    'routes': [
                        {
                            'name': f"storage-v1-object-{kind.replace('/', '-')}",
                            'strip_path': True,
                            'paths': [f'/storage/v1/object/{kind}/'],
                        }
                    ],
                    'plugins': [{'name': 'cors'}],
                }
                for kind in ('public', 'sign', 'upload/sign')
            ],
            # Meta service
            {
                'name': 'meta',
                'url': 'http://supabase-meta:8080/',
                'routes': [
                    {
                        'name': 'meta-all',
                        'strip_path': True,
                        'paths': ['/pg/']
                    }
                ],
                'plugins': [
                    {'name': 'cors'},
                    _dashboard_basic_auth(),
                    {'name': 'acl', 'config': {'allow': ['dashboard_user']}}
                ]
            },
            # Studio dashboard
            {
                'name': 'dashboard',
                'url': 'http://supabase-studio:3000/',
                'routes': [
                    {
                        'name': 'dashboard-all',
                        'strip_path': False,
                        'paths': ['/'],
                        # Restrict the catch-all to the Studio alias.
                        # Previously this
                        # route had NO hosts filter, so every unaliased
                        # request (graph.localhost, weaviate.localhost,
                        # etc.) silently fell through to Studio. The
                        # bare gateway hostname is now owned by the Atlas
                        # root dashboard.
                        'hosts': ['supabase-studio.localhost'],
                    }
                ],
                # basic-auth + ACL, like the /pg/ meta route above and
                # upstream Supabase's own kong template. The dashboard
                # ships no auth of its own (SQL-editor-level DB access),
                # and README/.env document DASHBOARD_USERNAME/PASSWORD as
                # gating Studio — without these plugins that promise was
                # false and Studio sat open on the gateway root.
                'plugins': [
                    {'name': 'cors'},
                    _dashboard_basic_auth(),
                    {'name': 'acl', 'config': {'allow': ['dashboard_user']}}
                ]
            }
        ]
    
    def generate_comfyui_service(self) -> Optional[Dict[str, Any]]:
        """Generate ComfyUI service configuration based on SOURCE."""
        source = self.get_env_value('COMFYUI_SOURCE')
        
        if source == 'disabled':
            return None
            
        service = {
            'name': 'comfyui-api',
            'routes': [
                {
                    'name': 'comfyui-api-all',
                    'strip_path': False,
                    # ComfyUI's web UI emits absolute URLs derived from
                    # the request Host header. Without preserve_host,
                    # Kong forwards Host=comfyui-gpu:18188 and the
                    # browser cannot resolve that internal Docker name.
                    # Same pattern as n8n / LiteLLM / MinIO / Ray.
                    'preserve_host': True,
                    'hosts': ['comfyui.localhost']
                }
            ],
            'plugins': [{'name': 'cors'}]
        }
        
        # Dynamic URL based on SOURCE
        if source in ('localhost', 'managed-localhost-mps'):
            # Both are host processes reached via host.docker.internal. The
            # plain localhost source listens on COMFYUI_LOCALHOST_PORT (a
            # user-run ComfyUI); the Atlas-managed Apple-Silicon/MPS host
            # (#335) listens on COMFYUI_MPS_LOCALHOST_PORT. The previous code
            # had no branch for managed-localhost-mps, so it fell through to
            # the dead container URL (http://comfyui:18188) — the Kong route
            # to ComfyUI was unreachable under that source (#610).
            if source == 'managed-localhost-mps':
                port_var, default_port = 'COMFYUI_MPS_LOCALHOST_PORT', '8188'
            else:
                port_var, default_port = 'COMFYUI_LOCALHOST_PORT', '8000'
            localhost_url = self._localhost_url(port_var, default_port)
            parsed = urlparse(localhost_url)
            probe_port = parsed.port or int(default_port)
            self.check_localhost_service('localhost', probe_port, 'ComfyUI')
            service['url'] = localhost_url
        elif source in ['container-cpu', 'container-gpu']:
            service['url'] = 'http://comfyui:18188/'
        else:
            # Default to container
            service['url'] = 'http://comfyui:18188/'

        return service
    
    def generate_n8n_service(self) -> Optional[Dict[str, Any]]:
        """Generate N8N service configuration based on SOURCE."""
        source = self.get_env_value('N8N_SOURCE')
        
        if source == 'disabled':
            return None
            
        return {
            'name': 'n8n-api',
            'url': 'http://n8n:5678/',
            # Bundled webhooks hold the response open (research polling, LLM
            # summaries, ComfyUI wait_for_completion up to the backend's
            # 300 s); a 60 s read/write timeout returned 504 while the run
            # continued. Read/write follow the 300 s gateway default.
            'connect_timeout': 60000,
            'routes': [
                {
                    'name': 'n8n-api-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['n8n.localhost']
                }
            ],
            'plugins': [
                {'name': 'cors'},
                {'name': 'request-transformer', 'config': {
                    # Kong DB-less config takes header values literally (no
                    # env interpolation) — resolve the port at generation
                    # time or n8n bakes the unexpanded token into webhook
                    # and editor URLs served via this alias. Kong replaces
                    # X-Forwarded-Host with its own portless value, so the
                    # RFC 7239 Forwarded header (which n8n's push origin
                    # check reads first) carries the host:port that matches
                    # the browser's Origin; without it the editor's live
                    # connection is closed as "Invalid origin".
                    'add': {'headers': self._n8n_forwarded_headers()}
                }}
            ]
        }
    
    def _n8n_forwarded_headers(self) -> List[str]:
        host = 'n8n.localhost:' + (
            self.get_env_value('KONG_HTTP_PORT') or str(DEFAULT_BASE_PORT)
        )
        return [f'X-Forwarded-Host: {host}', f'Forwarded: host={host};proto=http']

    def generate_searxng_service(self) -> Optional[Dict[str, Any]]:
        """Generate SearxNG service configuration based on SOURCE."""
        source = self.get_env_value('SEARXNG_SOURCE')

        if source == 'disabled':
            return None

        return {
            'name': 'searxng-api',
            'url': 'http://searxng:8080/',
            'routes': [
                {
                    'name': 'searxng-api-all',
                    'strip_path': False,
                    # SearXNG's web UI builds redirect / preference URLs
                    # from the Host header. Without preserve_host, Kong
                    # forwards Host=searxng:8080 which the browser then
                    # cannot resolve. Same pattern as n8n / LiteLLM.
                    'preserve_host': True,
                    'hosts': ['search.localhost']
                }
            ],
            'plugins': [
                {'name': 'cors'},
                {
                    'name': 'rate-limiting',
                    'config': {
                        'minute': 60,
                        'hour': 1000,
                        'policy': 'local',
                        # NB: Kong 3.x logs ``config.redis_* is deprecated``
                        # warnings at startup for this plugin even though
                        # ``policy: local`` means none of the redis_* keys
                        # are actually used. Tried providing the new nested
                        # ``redis: {...}`` form — that makes it WORSE
                        # (every flat-key default still gets normalized
                        # and warned, plus the explicit ones). The plugin
                        # schema itself ships these defaults; only Kong 4.0
                        # drops them. Documented in
                        # docs/operations/expected-startup-warnings.md.
                    }
                }
            ]
        }

    def generate_mcp_servers_service(self) -> Optional[Dict[str, Any]]:
        """Generate curated MCP service route based on SOURCE."""
        if self.get_env_value('MCP_SERVERS_SOURCE') != 'container':
            return None

        return {
            'name': 'mcp-servers',
            'url': 'http://mcp-servers:8000/',
            'routes': [
                {
                    'name': 'mcp-servers-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['mcp.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_jupyterhub_service(self) -> Optional[Dict[str, Any]]:
        """Generate JupyterHub service configuration based on SOURCE."""
        source = self.get_env_value('JUPYTERHUB_SOURCE')

        if source == 'disabled':
            return None

        return {
            'name': 'jupyterhub-api',
            'url': 'http://jupyterhub:8888/',
            'routes': [
                {
                    'name': 'jupyterhub-api-all',
                    'strip_path': False,
                    # JupyterHub emits login / spawn redirects derived
                    # from the Host header. Without preserve_host, Kong
                    # forwards Host=jupyterhub:8888 and the browser then
                    # cannot resolve that internal Docker hostname.
                    # Same pattern as n8n / LiteLLM / Ray.
                    'preserve_host': True,
                    'hosts': ['jupyter.localhost']
                }
            ],
            'plugins': [{'name': 'cors'}]
        }

    def generate_openclaw_service(self) -> Optional[Dict[str, Any]]:
        """Generate OpenClaw service configuration based on SOURCE."""
        source = self.get_env_value('OPENCLAW_SOURCE')

        if source == 'disabled':
            return None

        service = {
            'name': 'openclaw-api',
            'routes': [
                {
                    'name': 'openclaw-api-all',
                    'strip_path': False,
                    'hosts': ['openclaw.localhost'],
                    # OpenClaw ships a browser-facing admin dashboard SPA.
                    # Without preserve_host, Kong forwards the upstream
                    # service's host (openclaw-gateway:18789) and the SPA's
                    # asset URLs / redirects bake that internal hostname,
                    # which is unreachable from the operator's browser
                    # (docs/CONTRIBUTING-services.md §14.2).
                    'preserve_host': True,
                }
            ],
            'plugins': [{'name': 'cors'}]
        }

        # Dynamic URL based on SOURCE
        if source == 'localhost':
            localhost_url = self._localhost_url('OPENCLAW_LOCALHOST_PORT', '63065')
            probe_port = urlparse(localhost_url).port or 63065
            self.check_localhost_service('localhost', probe_port, 'OpenClaw')
            service['url'] = localhost_url
        else:
            service['url'] = 'http://openclaw-gateway:18789/'

        return service

    def generate_hermes_service(self) -> Optional[Dict[str, Any]]:
        """Generate Hermes Agent service configuration based on SOURCE.

        Kong routes traffic to the Hermes dashboard (port 9119), NOT to
        the OpenAI-compatible API (port 8642). Reason: the API is reached
        by other containers via internal DNS (http://hermes:8642) and
        doesn't need a Kong route; the dashboard is a browser UI and
        benefits from the hermes.localhost alias.

        Gated on:
          - HERMES_SOURCE != disabled
          - HERMES_DASHBOARD_ENABLED is truthy (default false; when false,
            no dashboard to route to — drop the route to avoid a 502).
        """
        source = self.get_env_value('HERMES_SOURCE')

        if (self.get_env_value('KONG_API_GATEWAY_SOURCE', 'container') or '').strip() != 'container':
            return None

        if source == 'disabled':
            return None

        dashboard_enabled = (self.get_env_value('HERMES_DASHBOARD_ENABLED', 'false') or 'false').lower()
        if dashboard_enabled not in ('true', '1', 'yes', 'on'):
            return None

        service = {
            'name': 'hermes-dashboard',
            'routes': [
                {
                    'name': 'hermes-dashboard-all',
                    'strip_path': False,
                    # Hermes dashboard is an SPA that constructs API /
                    # asset URLs from the request Host header. Without
                    # preserve_host, Kong forwards Host=hermes:9119 and
                    # the browser cannot resolve it. The MinIO route's
                    # comment already cites Hermes as an exemplar of
                    # this pattern — restore conformance here.
                    'preserve_host': True,
                    'hosts': ['hermes.localhost']
                }
            ],
            # The dashboard runs in upstream insecure mode (no login) and its
            # Chat tab drives the agent's tools, so the route carries the same
            # dashboard Basic auth + ACL as the other operator UIs.
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ]
        }

        if source == 'localhost':
            # The browser-facing dashboard runs on a SEPARATE host port from
            # the API (which goes through HERMES_LOCALHOST_PORT consumed by
            # runtime_sc's HERMES_ENDPOINT). Kong's hermes.localhost alias
            # must target the dashboard; otherwise the user lands on the
            # OpenAI-compatible API JSON instead of the UI. Mirror of the
            # NEO4J_LOCALHOST_HTTP_PORT / NEO4J_LOCALHOST_BOLT_PORT split.
            localhost_url = self._localhost_url('HERMES_LOCALHOST_DASHBOARD_PORT', '9119')
            probe_port = urlparse(localhost_url).port or 9119
            self.check_localhost_service('localhost', probe_port, 'Hermes Dashboard')
            service['url'] = localhost_url
        else:  # container
            service['url'] = 'http://hermes:9119/'

        return service

    def generate_tei_reranker_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for TEI Reranker — pure REST inference, no SPA.

        Routes ``rerank.localhost:${KONG_HTTP_PORT}`` to the TEI
        text-embeddings-inference container at ``http://tei-reranker:80/``.

        Unlike browser-facing SPAs (n8n, LiteLLM, Hermes, etc.), the
        TEI Reranker serves only a JSON REST API. ``preserve_host`` is
        intentionally NOT set (defaults False) — the upstream cares only
        about the request path, not the Host header, and there are no
        redirects to break.

        Gated on ``TEI_RERANKER_SOURCE != disabled``.  When disabled, no
        ``tei-reranker`` container exists and the route would 502 — skip it.
        """
        source = self.get_env_value("TEI_RERANKER_SOURCE", "disabled")
        if not source or source == "disabled":
            return None

        if source == "localhost":
            url = self._localhost_url("TEI_RERANKER_LOCALHOST_PORT", "63049")
        else:  # container-cpu | container-gpu
            url = "http://tei-reranker:80/"

        return {
            "name": "tei-reranker",
            "url": url,
            "routes": [
                {
                    "name": "tei-reranker-all",
                    "strip_path": False,
                    # preserve_host is omitted (defaults False) — REST-only
                    # endpoint; no SPA redirect-URL construction from Host.
                    "hosts": ["rerank.localhost"],
                }
            ],
            "plugins": [{"name": "cors"}],
        }

    def generate_asset_worker_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the Asset Worker glTF post-processing REST API.

        Gated on ``ASSET_WORKER_SOURCE != disabled`` (its only enabled variant is
        ``container``). Like tei-reranker it is a JSON REST API, not an SPA, so
        ``preserve_host`` is left False. The manifest alias + ``--setup-hosts``
        entry promise this route (README §2), so without it the documented
        ``asset-worker.localhost`` host 404s at Kong.
        """
        if self.get_env_value("ASSET_WORKER_SOURCE", "disabled") == "disabled":
            return None
        # One request runs three converter commands, each up to
        # ASSET_WORKER_TIMEOUT_SECONDS; the gateway's 300 s default 504'd a
        # long one while the worker kept its only slot.
        worker_ms = _asset_worker_timeout_ms(
            self.get_env_value("ASSET_WORKER_TIMEOUT_SECONDS", "300")
        )
        return {
            "name": "asset-worker",
            "url": "http://asset-worker:8095/",
            "read_timeout": worker_ms,
            "write_timeout": worker_ms,
            "routes": [
                {
                    "name": "asset-worker-all",
                    "strip_path": False,
                    "hosts": ["asset-worker.localhost"],
                }
            ],
            "plugins": [{"name": "cors"}],
        }

    def generate_asset_baker_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the Asset Baker texture-bake REST API.

        Gated on ``ASSET_BAKER_SOURCE != disabled`` (its only enabled variant is
        ``container-cpu``). JSON REST API, so ``preserve_host`` is left False.
        The manifest alias + ``--setup-hosts`` entry promise this route
        (README §2), so without it ``asset-baker.localhost`` 404s at Kong.
        """
        if self.get_env_value("ASSET_BAKER_SOURCE", "disabled") == "disabled":
            return None
        # A bake may run ASSET_BAKER_TIMEOUT_SECONDS (600 s default); the
        # gateway's 300 s default 504'd it while the worker kept the slot.
        bake_ms = _bake_timeout_ms(self.get_env_value("ASSET_BAKER_TIMEOUT_SECONDS", "600"))
        return {
            "name": "asset-baker",
            "url": "http://asset-baker:8096/",
            "read_timeout": bake_ms,
            "write_timeout": bake_ms,
            "routes": [
                {
                    "name": "asset-baker-all",
                    "strip_path": False,
                    "hosts": ["asset-baker.localhost"],
                }
            ],
            "plugins": [{"name": "cors"}],
        }

    def generate_lightrag_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for LightRAG — WebUI SPA at /webui, preserve_host required.

        Routes ``lightrag.localhost:${KONG_HTTP_PORT}`` to the LightRAG
        container at ``http://lightrag:9621/``.

        Why ``preserve_host: True``: LightRAG ships a React-based WebUI at
        ``/webui``. The SPA constructs asset and API URLs from the Host
        header. Without ``preserve_host``, Kong rewrites Host to
        ``lightrag:9621`` and the browser cannot resolve that internal Docker
        hostname. Same pattern as n8n / LiteLLM / Hermes.

        Gated on ``LIGHTRAG_SOURCE != disabled``. When disabled, no
        ``lightrag`` container exists and the route would 502 — skip it.
        """
        source = self.get_env_value("LIGHTRAG_SOURCE", "disabled")
        if not source or source == "disabled":
            return None

        if source == "localhost":
            url = self._localhost_url("LIGHTRAG_LOCALHOST_PORT", "63068")
        else:  # container
            url = "http://lightrag:9621/"

        return {
            "name": "lightrag",
            "url": url,
            "routes": [
                {
                    "name": "lightrag-all",
                    "strip_path": False,
                    # LightRAG WebUI SPA at /webui derives asset and API URLs
                    # from the Host header — preserve_host is mandatory
                    # (docs/CONTRIBUTING-services.md §14.2).
                    "preserve_host": True,
                    "hosts": ["lightrag.localhost"],
                }
            ],
            "plugins": [{"name": "cors"}],
        }

    def generate_minio_service(self) -> Optional[Dict[str, Any]]:
        """Generate MinIO console Kong route.

        Routes ``minio.localhost:${KONG_HTTP_PORT}`` to the MinIO admin
        console on internal port 9001 (host port ``MINIO_CONSOLE_PORT``,
        default 63021; 63020 is the S3 API ``MINIO_PORT``). The S3 API at port 9000 is deliberately NOT
        aliased — S3 clients use full URLs with explicit ports anyway
        and don't benefit from a friendly hostname.

        Why ``preserve_host: True``: MinIO's React console SPA reads
        the Host header to build login redirect / session cookie
        scopes. Without ``preserve_host``, Kong rewrites Host to
        ``minio:9001`` (the upstream) and the browser then can't
        resolve that hostname. Same pattern as n8n / LiteLLM / Hermes.

        Gated on ``MINIO_SOURCE != disabled``. When disabled there's
        no MinIO container to route to and the alias would 502.
        """
        source = self.get_env_value('MINIO_SOURCE')
        if source == 'disabled':
            return None

        return {
            'name': 'minio-console',
            'url': 'http://minio:9001/',
            'routes': [
                {
                    'name': 'minio-console-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['minio.localhost']
                }
            ],
            'plugins': [{'name': 'cors'}]
        }

    def generate_minio_s3_service(self) -> Optional[Dict[str, Any]]:
        """Generate the MinIO S3 API Kong route.

        Routes ``s3.minio.localhost:${KONG_HTTP_PORT}`` to the MinIO S3 API
        on internal port 9000 — a friendly, BASE_PORT-independent host for
        external S3-compatible tools (separate from the console route at
        ``minio.localhost`` -> 9001). Declared as ``extra_kong_aliases`` in
        ``services/minio/service.yml`` so ``--setup-hosts`` wires the host.

        ``preserve_host: True`` keeps the client's signed Host header intact
        so S3 SigV4 validates through the proxy (path-style addressing). The
        host port (``MINIO_PORT``, default 63020) remains the direct,
        proxy-free path and is the recommended one for heavy/upload traffic.

        Gated on ``MINIO_SOURCE != disabled`` (no container to route to
        otherwise — the alias would 502).
        """
        source = self.get_env_value('MINIO_SOURCE')
        if source == 'disabled':
            return None

        return {
            'name': 'minio-s3',
            'url': 'http://minio:9000/',
            'routes': [
                {
                    'name': 'minio-s3-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['s3.minio.localhost']
                },
                # MINIO_PROMETHEUS_AUTH_TYPE=public lets Prometheus scrape
                # minio:9000 on the internal network; through Kong the same
                # metrics would be open to any local page (#1386).
                self._blocked_paths_route(
                    'minio-s3-metrics-blocked', 's3.minio.localhost',
                    # v2 (/minio/v2/metrics/*), v3 (/minio/metrics/v3/*) and
                    # the legacy /minio/prometheus/metrics all honour it.
                    [rf'/minio{_ANY_SLASH}(?:v[23]{_ANY_SLASH}metrics|metrics{_ANY_SLASH}v3'
                     rf'|prometheus{_ANY_SLASH}metrics)'],
                ),
            ],
            'plugins': [{'name': 'cors'}]
        }

    def generate_trino_service(self) -> Optional[Dict[str, Any]]:
        """Generate Trino coordinator UI/API route based on SOURCE."""
        if self.get_env_value('TRINO_SOURCE') != 'container':
            return None

        return {
            'name': 'trino',
            'url': 'http://trino:8080/',
            'routes': [
                {
                    'name': 'trino-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['trino.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                # Trino refuses any request carrying a password over plain
                # HTTP ("Password not allowed for insecure authentication"),
                # so the Kong credential must not be forwarded upstream.
                {'name': 'basic-auth', 'config': {'hide_credentials': True}},
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_redpanda_service(self) -> Optional[Dict[str, Any]]:
        """Generate authenticated Redpanda Console route based on SOURCE."""
        if self.get_env_value('REDPANDA_SOURCE') != 'container':
            return None

        return {
            'name': 'redpanda-console',
            'url': 'http://redpanda-console:8080/',
            'routes': [
                {
                    'name': 'redpanda-console-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['redpanda.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_ray_service(self) -> Optional[Dict[str, Any]]:
        """Generate Ray dashboard Kong route.

        Routes ``ray.localhost:${KONG_HTTP_PORT}`` to the Ray dashboard
        at ``http://ray-head:8265``.

        Why ``preserve_host: True``: the Ray dashboard SPA constructs
        redirect and asset URLs from the Host header. Without
        ``preserve_host``, Kong rewrites Host to ``ray-head:8265`` and
        the browser cannot resolve that internal Docker hostname. Same
        pattern as n8n / LiteLLM / MinIO.

        Basic-auth is applied using the shared ``DASHBOARD_USERNAME`` /
        ``DASHBOARD_PASSWORD`` credentials (same consumer as the
        Supabase meta route), so the dashboard is not exposed without
        authentication.

        Gated on ``RAY_SOURCE`` ∈ {``ray-container-cpu``,
        ``ray-container-gpu``}. When ``RAY_SOURCE=disabled``, no
        ``ray-head`` container exists and the route would immediately
        502 — so we skip it.
        """
        source = self.get_env_value('RAY_SOURCE')

        if source not in ('ray-container-cpu', 'ray-container-gpu'):
            return None

        return {
            'name': 'ray-dashboard',
            'url': 'http://ray-head:8265/',
            'routes': [
                {
                    'name': 'ray-dashboard-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['ray.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    # ── Uniform SPA-style routes ─────────────────────────────────────
    # Four services share one exact route shape: gate on SOURCE ==
    # 'container', route the whole host with preserve_host (SPAs bake
    # hostnames into redirects/assets — CONTRIBUTING-services.md §14.2)
    # and CORS only. Data-driven so the next observability-style
    # service is one row, not a 26-line method.
    #   (env var, kong service name, upstream url, alias host)
    _SIMPLE_CONTAINER_ROUTES = [
        # Prometheus UI/API: internal-network scrape paths mean the data
        # isn't sensitive behind Kong; pair with Grafana for dashboards.
        ('PROMETHEUS_SOURCE', 'prometheus', 'http://prometheus:9090/',
         'prometheus.localhost'),
        ('SPARK_SOURCE', 'spark-master-ui', 'http://spark-master:8080/',
         'spark.localhost'),
        ('SPARK_SOURCE', 'spark-history-ui', 'http://spark-history:18080/',
         'spark-history.localhost'),
        # Airflow: same alias serves the Web UI and the REST API (/api/v2/).
        ('AIRFLOW_SOURCE', 'airflow', 'http://airflow-webserver:8080/',
         'airflow.localhost'),
    ]

    def _generate_simple_container_route(
        self, env_var: str, name: str, url: str, host: str,
    ) -> Optional[Dict[str, Any]]:
        """One uniform container-gated SPA route (see table above).

        When the SOURCE isn't `container`, the upstream container doesn't
        exist and the route would 502 — return None to skip it.
        """
        if self.get_env_value(env_var) != 'container':
            return None
        return {
            'name': name,
            'url': url,
            'routes': [
                {
                    'name': f'{name}-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': [host],
                }
            ],
            'plugins': [
                {'name': 'cors'},
            ],
        }

    @staticmethod
    def _blocked_paths_route(name: str, host: str, paths: List[str]) -> Dict[str, Any]:
        """A route that answers 403 for ``paths`` on ``host`` without reaching
        the upstream. Host plus path outranks the host-only alias route (#1386)."""
        return {
            'name': name,
            'strip_path': False,
            'hosts': [host],
            'paths': list(paths),
            'plugins': [{
                'name': 'request-termination',
                'config': {'status_code': 403,
                           'message': 'Blocked at the gateway; use the internal network.'},
            }],
        }

    def generate_prometheus_service(self) -> Optional[Dict[str, Any]]:
        service = self._generate_simple_container_route(*self._SIMPLE_CONTAINER_ROUTES[0])
        if service is not None:
            # The lifecycle API is off (#1407). This route stays as a second guard:
            # through Kong any page could POST /-/quit cross-site.
            service['routes'].append(self._blocked_paths_route(
                'prometheus-lifecycle-blocked', 'prometheus.localhost',
                [rf'/-{_ANY_SLASH}(quit|reload)'],
            ))
        return service

    def generate_spark_master_service(self) -> Optional[Dict[str, Any]]:
        return self._generate_simple_container_route(*self._SIMPLE_CONTAINER_ROUTES[1])

    def generate_spark_history_service(self) -> Optional[Dict[str, Any]]:
        return self._generate_simple_container_route(*self._SIMPLE_CONTAINER_ROUTES[2])

    def generate_airflow_service(self) -> Optional[Dict[str, Any]]:
        return self._generate_simple_container_route(*self._SIMPLE_CONTAINER_ROUTES[3])

    def generate_grafana_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for Grafana UI.

        `preserve_host: True` is critical — Grafana is an SPA that builds
        redirect URLs from the Host header. Without `preserve_host`, Kong
        rewrites Host to `grafana:3000` and the browser can't resolve it.

        Admin auth is handled by Grafana itself (GF_SECURITY_ADMIN_*), not by
        Kong, so we don't add basic-auth here.

        Gated on `GRAFANA_SOURCE=container`. When disabled, no `grafana`
        container exists and the route would 502 — so we skip it.
        """
        source = self.get_env_value('GRAFANA_SOURCE')
        if source != 'container':
            return None
        return {
            'name': 'grafana',
            'url': 'http://grafana:3000/',
            'routes': [
                {
                    'name': 'grafana-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['grafana.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
            ],
        }

    def generate_langfuse_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for Langfuse UI/API.

        Langfuse has its own login/project model, but the first Atlas slice
        still fronts the browser route with the same dashboard-user
        basic-auth/ACL guard as Supabase Studio and the MCP endpoint. This
        keeps the disabled-by-default observability surface private on local
        stacks while preserving Host for app redirects.
        """
        if self.get_env_value('LANGFUSE_SOURCE') != 'container':
            return None
        return {
            'name': 'langfuse',
            'url': 'http://langfuse-web:3000/',
            'routes': [
                {
                    'name': 'langfuse-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['langfuse.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_trueforge_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the TrueForge agent-runtime UI/API.

        TrueForge runs with its fixed local admin identity (no OIDC in-stack,
        #1159 Q4), so the browser route gets the same dashboard-user
        basic-auth/ACL guard as Langfuse and MLflow. PUBLIC_BASE_URL points at
        this route; the direct host port stays loopback-bound.
        """
        if self.get_env_value('TRUEFORGE_SOURCE') != 'container':
            return None
        return {
            'name': 'trueforge',
            'url': 'http://trueforge:8790/',
            'routes': [
                {
                    'name': 'trueforge-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['trueforge.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_mlflow_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the MLflow UI/API."""
        if self.get_env_value('MLFLOW_SOURCE') != 'container':
            return None
        return {
            'name': 'mlflow',
            'url': 'http://mlflow:5000/',
            'routes': [
                {
                    'name': 'mlflow-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['mlflow.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_label_studio_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the Label Studio UI/API."""
        if self.get_env_value('LABEL_STUDIO_SOURCE') != 'container':
            return None
        return {
            'name': 'label-studio',
            'url': 'http://label-studio:8080/',
            'routes': [
                {
                    'name': 'label-studio-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['label-studio.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_verba_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the archived Verba RAG demo UI."""
        if self.get_env_value('VERBA_SOURCE') != 'container':
            return None
        return {
            'name': 'verba',
            'url': 'http://verba:8000/',
            'routes': [
                {
                    'name': 'verba-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['verba.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_crawl4ai_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the Crawl4AI UI/API.

        Kong adds the same local dashboard auth wrapper as Langfuse/MLflow.
        Crawl4AI's own bearer-token requirement remains in force for every
        endpoint except /health.
        """
        if self.get_env_value('CRAWL4AI_SOURCE') != 'container':
            return None
        return {
            'name': 'crawl4ai',
            'url': 'http://crawl4ai:11235/',
            'routes': [
                {
                    'name': 'crawl4ai-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['crawl4ai.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                _dashboard_basic_auth(),
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def generate_tika_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for the Apache Tika fallback extractor."""
        source = self.get_env_value("TIKA_SOURCE")
        if source == "container":
            url = "http://tika:9998/"
        elif source == "tika-localhost":
            url = self._localhost_url("TIKA_LOCALHOST_PORT", "9998")
        else:
            return None
        return {
            "name": "tika",
            "url": url,
            "routes": [
                {
                    "name": "tika-all",
                    "strip_path": False,
                    "preserve_host": True,
                    "hosts": ["tika.localhost"],
                }
            ],
            "plugins": [
                {"name": "cors"},
                _dashboard_basic_auth(),
                {"name": "acl", "config": {"allow": ["dashboard_user"]}},
            ],
        }

    def generate_llm_graph_builder_services(self) -> List[Dict[str, Any]]:
        """Kong routes for Neo4j LLM Graph Builder UI and browser API."""
        if self.get_env_value("LLM_GRAPH_BUILDER_SOURCE") != "container":
            return []

        plugins = [
            {"name": "cors"},
            _dashboard_basic_auth(),
            {"name": "acl", "config": {"allow": ["dashboard_user"]}},
        ]
        return [
            {
                "name": "llm-graph-builder",
                "url": "http://llm-graph-builder-frontend:8080/",
                "routes": [
                    {
                        "name": "llm-graph-builder-all",
                        "strip_path": False,
                        "preserve_host": True,
                        "hosts": ["graphbuilder.localhost"],
                    }
                ],
                "plugins": plugins,
            },
            {
                "name": "llm-graph-builder-api",
                "url": "http://llm-graph-builder-backend:8000/",
                "routes": [
                    {
                        "name": "llm-graph-builder-api-all",
                        "strip_path": False,
                        "preserve_host": True,
                        "hosts": ["graphbuilder-api.localhost"],
                    },
                    # Same-origin API path for the browser UI. Upstream axios
                    # sends no credentials cross-origin, so calls to the
                    # separate API host always met Kong's basic-auth as 401;
                    # under the UI's own origin the browser reuses the Basic
                    # credential it already holds.
                    {
                        "name": "llm-graph-builder-api-same-origin",
                        "strip_path": True,
                        "preserve_host": True,
                        "hosts": ["graphbuilder.localhost"],
                        "paths": ["/atlas-api"],
                    },
                ],
                "plugins": plugins,
            },
        ]

    def generate_flower_service(self) -> Optional[Dict[str, Any]]:
        """Kong route for Flower, the Celery worker monitor."""
        if self.get_env_value('CELERY_SOURCE') != 'container':
            return None
        return {
            'name': 'flower',
            'url': 'http://flower:5555/',
            'routes': [
                {
                    'name': 'flower-all',
                    'strip_path': False,
                    'preserve_host': True,
                    'hosts': ['flower.localhost'],
                }
            ],
            'plugins': [
                {'name': 'cors'},
                # Credentials stay visible: Flower checks the same dashboard
                # pair itself (FLOWER_BASIC_AUTH, services/celery/compose.yml).
                {'name': 'basic-auth'},
                {'name': 'acl', 'config': {'allow': ['dashboard_user']}},
            ],
        }

    def get_adaptive_services(self) -> List[Dict[str, Any]]:
        """Get adaptive services (always containerized when enabled)."""
        services = []

        # Backend API
        backend_service = self.generate_backend_service()
        if backend_service:
            services.append(backend_service)
            services.extend(self.generate_backend_timeout_services())

        # Open WebUI
        openwebui_service = self.generate_openwebui_service()
        if openwebui_service:
            services.append(openwebui_service)

        # LiteLLM gateway — always-on (no SOURCE variation).
        services.append(self.generate_litellm_service())

        return services
    
    def _backend_auth_plugins(self, mode: str) -> List[Dict[str, Any]]:
        """Kong auth plugin stack for a backend route in the given auth mode.

        ``key-auth`` → [key-auth, acl(backend_api)] (requires BACKEND_KONG_API_KEY).
        ``disabled`` / ``open`` → [] (no auth). ``cors`` lives at the service
        level so it applies to every route regardless of auth composition.
        """
        if mode != 'key-auth':
            return []
        if not self.get_env_value('BACKEND_KONG_API_KEY', ''):
            raise ValueError(
                "BACKEND_KONG_AUTH=key-auth requires BACKEND_KONG_API_KEY"
            )
        return [
            # No hide_credentials: plugins declaring `auth: key-auth` re-check
            # the forwarded `apikey` inside the backend (require_plugin_gateway_key),
            # including via this catch-all. The OTel Collector blanks `apikey`
            # in span URLs and the access log redacts it instead.
            {'name': 'key-auth', 'config': {'key_names': ['apikey'], 'key_in_query': True}},
            {'name': 'acl', 'config': {'allow': ['backend_api']}},
        ]

    def _backend_uses_key_auth(self) -> bool:
        """True when the base default OR any per-plugin override is key-auth
        (so a consumer/credential must be materialized)."""
        if self._backend_kong_auth_mode() == 'key-auth':
            return True
        return any(mode == 'key-auth' for _prefix, mode in self.plugin_route_auth)

    def generate_backend_service(self) -> Optional[Dict[str, Any]]:
        """Generate Backend API service configuration based on SOURCE.

        With no shared per-plugin auth overrides (the base-Atlas case) this emits the
        historical single ``backend-api-all`` route with a service-level plugin
        stack — byte-identical to before. When plugin.yml manifests declare
        per-prefix auth (#402), the route is split: one route per overridden
        prefix carries its own auth stack, and the catch-all keeps the backend
        default (``BACKEND_KONG_AUTH``). Auth plugins move to the route level so
        an ``open`` prefix is not weakened by a ``key-auth`` default and vice
        versa; ``cors`` stays at the service level (applies to all routes).
        """
        source = self.get_env_value('BACKEND_SOURCE')

        if source == 'disabled':
            return None

        base_mode = self._backend_kong_auth_mode()
        timed_prefixes = {
            prefix for _name, prefix, _timeouts in self.plugin_route_timeouts
        }
        shared_route_auth = [
            (prefix, mode)
            for prefix, mode in self.plugin_route_auth
            if prefix not in timed_prefixes
        ]

        # Backward-compatible fast path: no per-plugin overrides → the exact
        # historical shape (auth at service level, single catch-all route).
        if not shared_route_auth:
            plugins = [{'name': 'cors'}]
            plugins.extend(self._backend_auth_plugins(base_mode))
            return {
                'name': 'backend-api',
                'url': 'http://backend:8000/',
                'routes': [
                    {
                        'name': 'backend-api-all',
                        'strip_path': False,
                        'hosts': ['api.localhost']
                    }
                ],
                'plugins': plugins
            }

        # Route-level composition. Each path-bearing prefix route outranks the
        # host-only catch-all in Kong's router (a route with a `paths` match is
        # more specific than one matching host alone), so prefix requests hit
        # their own auth stack and everything else falls through to the default.
        # Route names are de-duplicated because distinct prefixes can slugify to
        # the same name (e.g. /a/b and /a-b) and Kong rejects duplicate route
        # names for the WHOLE declarative config (#402 review H1).
        routes: List[Dict[str, Any]] = []
        # Seed with the fixed catch-all name appended below, so a consumer plugin
        # whose prefix slugifies to it (route_prefix: /all -> 'backend-api-all')
        # is de-duplicated rather than producing two routes with the same name —
        # which Kong rejects for the WHOLE declarative config (gateway won't boot).
        route_names = self._backend_route_names()
        for prefix, mode in shared_route_auth:
            routes.append({
                'name': route_names[prefix],
                'strip_path': False,
                'hosts': ['api.localhost'],
                'paths': [prefix],
                'plugins': self._backend_auth_plugins(mode),
            })
        routes.append({
            'name': 'backend-api-all',
            'strip_path': False,
            'hosts': ['api.localhost'],
            'plugins': self._backend_auth_plugins(base_mode),
        })
        return {
            'name': 'backend-api',
            'url': 'http://backend:8000/',
            'routes': routes,
            'plugins': [{'name': 'cors'}],
        }

    def generate_backend_timeout_services(self) -> List[Dict[str, Any]]:
        """Dedicated backend services for plugin-declared Kong timeouts.

        Kong stores upstream timeouts on services rather than routes. Only
        plugins declaring at least one timeout get a dedicated service; all
        other traffic remains on ``backend-api``. A path-bearing route wins
        over the shared service's host-only catch-all.
        """
        if self.get_env_value('BACKEND_SOURCE') == 'disabled':
            return []

        route_names = self._backend_route_names()
        auth_by_prefix = dict(self.plugin_route_auth)
        base_mode = self._backend_kong_auth_mode()
        services: List[Dict[str, Any]] = []
        for plugin_name, prefix, policy in self.plugin_route_timeouts:
            # Buffering flags are route attributes; timeouts are service ones.
            route_fields = {k: v for k, v in policy.items() if k in KONG_ROUTE_FIELDS}
            service = {
                'name': f'backend-api-plugin-{plugin_name}',
                'url': 'http://backend:8000/',
                'routes': [
                    {
                        'name': route_names[prefix],
                        'strip_path': False,
                        'hosts': ['api.localhost'],
                        'paths': [prefix],
                        'plugins': self._backend_auth_plugins(
                            auth_by_prefix.get(prefix, base_mode)
                        ),
                        **route_fields,
                    }
                ],
                'plugins': [{'name': 'cors'}],
            }
            service.update({k: v for k, v in policy.items() if k not in KONG_ROUTE_FIELDS})
            services.append(service)
        return services

    def _backend_route_names(self) -> Dict[str, str]:
        """Allocate unique Kong route names across all backend services."""
        used_names: set[str] = {'backend-api-all'}
        route_names: Dict[str, str] = {}
        prefixes = [prefix for prefix, _mode in self.plugin_route_auth]
        prefixes.extend(
            prefix for _name, prefix, _timeouts in self.plugin_route_timeouts
        )
        for prefix in prefixes:
            if prefix in route_names:
                continue
            base = f'backend-api-{self._route_slug(prefix)}'
            name = base
            suffix = 2
            while name in used_names:
                name = f'{base}-{suffix}'
                suffix += 1
            used_names.add(name)
            route_names[prefix] = name
        return route_names

    @staticmethod
    def _route_slug(prefix: str) -> str:
        """Kong-safe route-name slug from a path prefix (/tableau/x → tableau-x)."""
        slug = prefix.strip('/').replace('/', '-')
        slug = ''.join(ch if (ch.isalnum() or ch == '-') else '-' for ch in slug)
        return slug or 'root'
    
    def generate_openwebui_service(self) -> Optional[Dict[str, Any]]:
        """Generate Open WebUI service configuration based on SOURCE."""
        source = self.get_env_value('OPEN_WEB_UI_SOURCE')

        if source == 'disabled':
            return None

        return {
            'name': 'openwebui-api',
            'url': 'http://open-web-ui:8080/',
            'routes': [
                {
                    'name': 'openwebui-api-all',
                    'strip_path': False,
                    # Open WebUI is an SPA that derives WebSocket and
                    # asset URLs from the Host header. Without
                    # preserve_host, Kong forwards Host=open-web-ui:8080
                    # which the browser cannot resolve. Same pattern as
                    # n8n / LiteLLM / Ray.
                    'preserve_host': True,
                    'hosts': ['chat.localhost']
                }
            ],
            'plugins': [{'name': 'cors'}]
        }

    def generate_litellm_service(self) -> Dict[str, Any]:
        """Generate LiteLLM gateway Kong route.

        Routes ``litellm.localhost:${KONG_HTTP_PORT}`` to the proxy at
        ``http://litellm:4000/``. The catch-all route covers ``/ui/``
        (admin dashboard), ``/v1/*`` (proxy API), and ``/spend/*``
        (usage telemetry) for callers that prefer a memorable hostname
        over the bare ``localhost:${LITELLM_PORT}``.

        Auto-redirect on ``/``: LiteLLM serves Swagger UI at its root
        and the admin dashboard at ``/ui/``. A bare visit to
        ``http://litellm.localhost:${KONG_HTTP_PORT}/`` would otherwise
        land on Swagger, which is not what operators reaching for the
        alias expect. A ``pre-function`` plugin (allowlisted in
        ``services/kong/compose.yml::KONG_PLUGINS``) short-circuits the
        request with a 302 to ``/ui/`` only when the requested path is
        exactly ``/``. Every other path falls through to the upstream
        unchanged, so ``/v1/*``, ``/spend/*``, and ``/openapi.json``
        still work via the alias. Operators who specifically want
        Swagger UI can still reach it at the direct port
        ``http://localhost:${LITELLM_PORT}/``.

        Always-on — LiteLLM is mandatory in this stack (no SOURCE
        variation, no dashboard-disable toggle). Unlike Hermes, the
        proxy serves both its API and its UI on the same port, so there
        is nothing to gate independently.

        Naming: ``litellm-gateway`` (not ``-api`` like the rest of the
        services and not ``-dashboard`` like Hermes's UI-only route).
        Neither standard label fits — this route exposes BOTH the
        ``/ui/`` admin dashboard AND the ``/v1/*`` proxy API on the
        same upstream. ``-gateway`` captures that dual role.
        """
        return {
            'name': 'litellm-gateway',
            'url': 'http://litellm:4000/',
            'routes': [
                {
                    'name': 'litellm-gateway-all',
                    'strip_path': False,
                    # ``preserve_host: True`` forwards the browser's
                    # original Host header (``litellm.localhost:KONG_HTTP_PORT``)
                    # to LiteLLM. Without this, Kong rewrites Host to
                    # the upstream (``litellm:4000``) and LiteLLM's SPA
                    # uses that internal Docker hostname when
                    # constructing the SSO login redirect, producing
                    # ``http://litellm:4000/ui/login/...`` which the
                    # browser cannot resolve. Same pattern as n8n's
                    # route.
                    'preserve_host': True,
                    'hosts': ['litellm.localhost'],
                    # Kong's `location /` forces proxy_buffering on, so
                    # KONG_NGINX_PROXY_PROXY_BUFFERING has no effect. Only
                    # this route field streams SSE completions as they arrive.
                    'response_buffering': False,
                    'plugins': [
                        {
                            'name': 'pre-function',
                            'config': {
                                'access': [
                                    'if kong.request.get_path() == "/" then '
                                    'return kong.response.exit(302, "", '
                                    '{ ["Location"] = "/ui/" }) end'
                                ]
                            }
                        }
                    ]
                }
            ],
            'plugins': [{'name': 'cors'}]
        }

    def write_config(self, config: Dict[str, Any], output_path: Path) -> bool:
        """
        Write Kong configuration to YAML file.
        
        Args:
            config: Kong configuration dictionary
            output_path: Path to write configuration file
            
        Returns:
            bool: True if successful
        """
        try:
            # The file carries the service-role JWT, the anon key and gateway
            # credentials. It stays 0644 because Kong runs as its own
            # in-container uid, which need not match the host owner. Kong
            # mounts this single file, so the container opens the file inode
            # directly and never traverses this directory: the owner-only
            # directory blocks other host users without blocking Kong.
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.parent.chmod(0o700)
            # The 0700 directory above protects this secret-bearing file;
            # following a symlink would write it somewhere unprotected.
            atomic_replace_text(
                output_path,
                yaml.dump(config, default_flow_style=False, sort_keys=False),
                mode=0o644,
            )

            return True
        except Exception as e:
            print(f"❌ Failed to write Kong configuration: {e}")
            return False
    
    def validate_config(self, config: Dict[str, Any]) -> List[str]:
        """
        Validate Kong configuration.
        
        Args:
            config: Kong configuration to validate
            
        Returns:
            list: List of validation errors (empty if valid)
        """
        errors = []
        
        # Check required top-level fields
        required_fields = ['_format_version', 'services']
        for field in required_fields:
            if field not in config:
                errors.append(f"Missing required field: {field}")
        
        # Validate services
        services = config.get('services', [])
        for i, service in enumerate(services):
            if 'name' not in service:
                errors.append(f"Service {i} missing name")
            if 'url' not in service:
                errors.append(f"Service {service.get('name', i)} missing URL")
        
        return errors
