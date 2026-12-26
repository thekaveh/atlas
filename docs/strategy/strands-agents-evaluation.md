# Strands Agents evaluation

Decision record for issue #2214. Tested on 2026-12-25.

## 1. Question

Is [Strands Agents](https://github.com/strands-agents/harness-sdk), an Apache-2.0 Python agent SDK from AWS, useful with Atlas without AWS? The rule was set before the test. Adopt the recipe if every check passes. Move it to a notebook if only the trace or the streaming check fails. Drop it if the tool call fails.

## 2. Result

The test used `strands-agents` 1.71.0, LiteLLM v1.84.0, the Atlas MCP server and `qwen3.8:latest` on a host Ollama.

| Check | Result |
|---|---|
| One turn that calls an `mcp-servers` tool through LiteLLM | Pass |
| Streaming and tool calls through LiteLLM | Pass. LiteLLM reports the wrong stop reason for a streamed tool turn; the SDK corrects it. |
| One trace in Langfuse | Pass, over OTLP. It is not linked to LiteLLM's own traces. |
| Runs without AWS | Yes, when the model is built explicitly. Without a model, the SDK uses Amazon Bedrock. |

## 3. Verdict

**Adopt the recipe.** It stays an example in [`examples/strands-litellm/`](../../examples/strands-litellm/README.md). It is not an Atlas service and is not in an Atlas image.

- For saved agents, schedules and approvals, use TrueForge. Strands is a library for agents that you write in Python.
- Do not add `strands-agents-tools`. It is archived and has open advisories.
- One small test does not show how a local model behaves on long tasks with many tools.
