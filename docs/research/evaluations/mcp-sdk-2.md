# MCP SDK 2 and FastMCP 4 evaluation

Status: complete, 2026-12-26 (#2297). The upgrade followed in #2466.

## 1. Question

Can the curated MCP server (`services/mcp-servers/`) move to an MCP SDK that supports protocol revision `2026-07-28`? Today it runs `fastmcp==3.4.10` with `mcp==1.30.0`, which stops at `2025-11-25`.

## 2. Results

The server code was not changed. The tests ran in a scratch environment with Python 3.12.9 on macOS arm64. Two version pairs were tested: `mcp` 2.3.0 with `fastmcp` 4.2.7 (named in the ticket), and `mcp` 2.4.1 with `fastmcp` 4.2.11 (the newest on PyPI on 2026-12-26). Both gave the same results, except where the table names one pair.

| Criterion | Result |
|---|---|
| Install over `requirements-test.txt` | Pass. It adds `mcp-types`, `httpx2`, `httpcore2` and `truststore`. |
| `atlas_mcp_server.py` imports and `build_server()` runs | Pass, no error. |
| Probe `test_conformance_supported_revision` (`2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25`) | Pass, all four. |
| Probe `test_conformance_unsupported_revision` | Pass. |
| Probe `test_conformance_unsupported_version_header` | Pass. |
| Probe `test_conformance_stateless` | Pass. |
| Probe `test_conformance_tool_error_and_cancel` | Pass. |
| All 31 tests in `test_mcp_servers_framework.py` | Pass on 2.4.1 with 4.2.11. One warning: `Tool.inputSchema` is now `input_schema`. |
| `http_app` options that Atlas uses | All exist: `stateless_http`, `json_response`, `host_origin_protection`, `allowed_hosts`, `allowed_origins`. |
| Revision `2026-07-28` over HTTP, with `mcp.Client` 2.4.1 | Pass. The client chose it, listed four tools and got an error result for an unknown tool. |
| The same client in `legacy` mode | Pass. It got `2025-11-25`. |
| `services/jupyterhub/build/requirements.txt` with `fastmcp==4.2.11` | Resolves for Python 3.12 on linux/amd64, with `mcp` 2.4.1. Notebook 15 was not run. |

Revision `2026-07-28` has no `initialize` handshake. Each request carries its version and client details in `_meta`, and the client may call `server/discover` first. The #1207 probes start with `initialize`, so they do not cover this revision.

Not tested: LiteLLM, Hermes, n8n and TrueForge as clients of the upgraded server, and the built image.

## 3. Recommendation

Verdict: PASS

A follow-up ticket can do the upgrade:

1. Pin `fastmcp==4.2.11` in `services/mcp-servers/runtime/requirements.txt` and in `services/jupyterhub/build/requirements.txt`, which must match. The locks then hold `mcp==2.4.1`.
2. Refresh the locks: `requirements-locked.txt` and `requirements-test-locked.txt` in `services/mcp-servers/runtime/`, and `services/jupyterhub/build/requirements-locked.txt`.
3. Add a probe for `2026-07-28` that sends `_meta` and no `initialize`. Add its row to `services/mcp-servers/README.md` section 4.1.
4. Replace `inputSchema` with `input_schema` in the test.
5. Before the release, call one tool through LiteLLM and run notebook 15.
