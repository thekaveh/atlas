# Interactive result view in agent chat: desk evaluation (#1222)

Status: desk research only. Criteria 1 to 3 need a live host, a trust-boundary test and an operator trial, none of which were run. No prototype. Snapshot: `develop` at `1dc548ea`, 2026-11-30.

## 1. Question

Whether one read-only, interactive result view (retrieval evidence or run status) can be shown inside an agent chat host, with a plain-text fallback, without widening what an agent can reach.

## 2. Protocol facts (sourced)

Sources are secondary where noted. Check the official specification before relying on a detail.

- MCP Apps is an optional MCP extension for interactive UI. It was proposed as SEP-1865 in November 2025 and announced as an official extension in January 2026 (`modelcontextprotocol.io/seps/1865`, `blog.modelcontextprotocol.io/posts/2026-01-26-mcp-apps`).
- A tool links to a UI template through `_meta.ui.resourceUri`. The template is a `ui://` resource served as `text/html;profile=mcp-app`.
- A host renders the template in a sandboxed iframe and passes the tool arguments and results to it. Results carry text for the model and optional `structuredContent` for rendering.
- Support is negotiated. A host without it still receives text results, so the view degrades (apps.extensions.modelcontextprotocol.io, secondary).
- The spec is still changing. Hosts with support: the January 2026 announcement lists Claude on web and desktop, and Goose. A third-party source also names ChatGPT. Neither list was verified against the host's own documentation.

## 3. Atlas facts (verified at the snapshot)

- No `ui://` resource and no `resourceUri` exist anywhere in `services`, `bootstrapper` or `docs`. Atlas serves no MCP Apps view today.
- The in-stack MCP server is `services/mcp-servers`. It serves FastMCP tools over streamable HTTP at `/mcp`: bounded Postgres reads, Neo4j read-only Cypher, and SearXNG search.
- Its manifest and README record the trust model as partial. `services/mcp-servers/README.md` line 68 says ingress authentication is partial: inside Docker, any backend-network container can call `http://mcp-servers:8000/mcp` without authentication. Line 70 says per-consumer MCP authorization is not supported.
- The retrieval evidence the ticket wants to show (cited chunks) lives in Weaviate behind the backend. No tool on `mcp-servers` returns chunks.

## 4. Trust boundary

An interactive view adds embedded content and a rendering boundary. The ticket's second criterion requires that it cannot invoke undeclared privileged actions or leak credentials. On the current model, any backend-network caller reaches the same tools, so a view that calls a tool inherits that exposure. The trust boundary is therefore the first blocker, before any host test.

## 5. Acceptance status

| Criterion | Status | What is needed |
|---|---|---|
| 1. View works in one documented host and version, and degrades to text elsewhere | Not run | A live host session, pinned to a version. Host support is unverified. |
| 2. Embedded content cannot invoke undeclared actions or leak credentials | Not run; blocked by section 4 | A decision on `mcp-servers` authorization, then a denied-capability test |
| 3. Operator completes the task in fewer steps in a recorded trial | Not run | An operator and a recorded trial |

The ticket's dependencies (#1205 retrieval explanations and the protocol-conformance issue F29) were not checked in this pass.

## 6. Recommendation

No decision. The desk evidence makes the trust boundary the first blocker. Settle `mcp-servers` authorization, then confirm host support against each host's documentation. The ticket allows a NO-GO if support or cost does not justify the view. That call needs the trial in criterion 3.
