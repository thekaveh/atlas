# Strategy & evaluation notes

This directory holds strategy and evaluation artifacts: go/no-go decisions,
recommendations, and decision records produced against specific GitHub
issues. They are not implementations — each evaluation is a separate
deliverable from any follow-up implementation ticket it unblocks.

## 1. Index

- [atlas-vnext-strategy-report.md](./atlas-vnext-strategy-report.md) — Atlas vNext strategic positioning report covering the platform's competitive framing and product-surface gaps.
- [authentik-sso-pilot-evaluation.md](./authentik-sso-pilot-evaluation.md) — Authentik-first SSO pilot recommendation, with Keycloak retained as the heavier enterprise alternative.
- [blender-mcp-container-source-evaluation.md](./blender-mcp-container-source-evaluation.md) — go/no-go evaluation for a `container` source on `blender-mcp` (issue #410); no implementation ships with it.
- [federation-contract.md](./federation-contract.md) — design-only contract for a capability worker joining a stack: capability records, enrollment, revocation, expiring leases and job-state ownership (issue #1062).
- [infisical-secrets-manager-evaluation.md](./infisical-secrets-manager-evaluation.md) — decision record for building a secrets manager on Infisical (issue #204).
- [langchain-stack-evaluation.md](./langchain-stack-evaluation.md) — per-item GO / NO-GO / DEFER verdicts for the LangChain / LangGraph / DeepAgents / open_deep_research / openwiki stack (issue #532).
- [openshell-agent-sandbox-evaluation.md](./openshell-agent-sandbox-evaluation.md) — CONDITIONAL GO for NVIDIA OpenShell as a host-managed, opt-in agent sandbox gateway, with its integration map across Atlas services and the repo, CLI, TUI and wizard practices worth adopting; no implementation ships with it.
- [rag-evaluation-matrix-evaluation.md](./rag-evaluation-matrix-evaluation.md) — go/no-go evaluation for a RAG approach-by-dataset evaluation matrix on top of Ragas (issue #416).
- [strands-agents-evaluation.md](./strands-agents-evaluation.md) — verdict for a Strands Agents recipe through LiteLLM and the Atlas MCP server (issue #2214): adopt as an example, not as a service.
- [zeppelin-spark-backend-decision.md](./zeppelin-spark-backend-decision.md) — Zeppelin Spark backend decision record (issue #247), unblocking implementation issue #211.
