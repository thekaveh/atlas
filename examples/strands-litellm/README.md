# Strands Agents through LiteLLM

This recipe runs one [Strands Agents](https://github.com/strands-agents/harness-sdk) turn through the Atlas LiteLLM gateway. The agent calls the `postgres_query` tool of the Atlas MCP server. The verdict is in [the evaluation](../../docs/strategy/strands-agents-evaluation.md).

## 1. Run it

Start Atlas with the MCP server. Langfuse is optional and receives the traces.

```bash
./start.sh --mcp-servers-source container --neo4j-graph-db-source container --langfuse-source container
```

```bash
export LITELLM_URL=http://localhost:<LITELLM_PORT> LITELLM_API_KEY=...
export MCP_URL=http://localhost:<MCP_SERVERS_PORT>/mcp
export LANGFUSE_URL=http://localhost:<LANGFUSE_PORT> LANGFUSE_PUBLIC_KEY=... LANGFUSE_SECRET_KEY=...   # optional
uv run --project examples/strands-litellm python examples/strands-litellm/recipe.py
```

- `MODEL_ID` selects the model (default `ollama/qwen3.8:latest`). `CONTEXT_WINDOW` sets its limit (default 32768), because Strands does not know a local model's limit.
- `--no-stream` asks LiteLLM for one complete answer.
- The recipe exits 1 when the tool call did not succeed.

**Key.** The recorded run used the LiteLLM master key, because Atlas does not yet register consumer keys in LiteLLM (#2321). Use a scoped virtual key when you have one. The recipe reads keys from the environment and never prints them.

## 2. Recorded output

Run on 2026-12-25 with `strands-agents` 1.71.0, LiteLLM v1.84.0 and `qwen3.8:latest` on a host Ollama:

```json
{
  "answer": "The query `select 1 as answer` returns the value **1**. ...",
  "stop_reason": "end_turn",
  "tool_calls": [["postgres_query", "success", "{\"rows\":[{\"answer\":1}],\"returned\":1,\"limit\":50}"]],
  "text_chunks": 35, "stream": true, "traces_sent": true,
  "usage": {"inputTokens": 787, "outputTokens": 67, "totalTokens": 854}
}
```

| Check | Result |
|---|---|
| Tool call through LiteLLM | Works, with and without streaming |
| Streaming | Works (35 text chunks). LiteLLM ends the tool turn with the wrong stop reason, `end_turn`. Strands corrects it and logs a warning. |
| Traces | Langfuse shows the trace `invoke_agent atlas-strands-recipe` with 7 observations. LiteLLM's own traces for the same calls are separate and not linked to it. |
