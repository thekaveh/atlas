"""One Strands Agents turn through LiteLLM that calls an Atlas MCP tool (#2214).

Run it as described in README.md. The model is built explicitly, because
Strands uses Amazon Bedrock when no model is given.
"""

import argparse
import base64
import json
import os
import sys

from strands import Agent
from strands.models.openai import OpenAIModel
from strands.telemetry import StrandsTelemetry
from strands.tools.mcp import MCPClient

TOOL = "postgres_query"
SYSTEM = "You answer with the help of tools. Never guess a value that a tool can return."
QUESTION = f"Call the {TOOL} tool with the SQL `select 1 as answer` and tell me the value it returns."


def require_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"set {name}; see README.md")
    return value


def send_traces():
    """Export the run to Langfuse when its three variables are set."""
    names = ("LANGFUSE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
    url, public, secret = (os.environ.get(name, "").strip() for name in names)
    if not (url and public and secret):
        return None
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    return StrandsTelemetry().setup_otlp_exporter(
        endpoint=f"{url.rstrip('/')}/api/public/otel/v1/traces", headers={"Authorization": f"Basic {token}"})


def build_model(stream):
    return OpenAIModel(
        client_args={"base_url": f"{require_env('LITELLM_URL').rstrip('/')}/v1", "api_key": require_env("LITELLM_API_KEY")},
        model_id=os.environ.get("MODEL_ID") or "ollama/qwen3.8:latest",
        context_window_limit=int(os.environ.get("CONTEXT_WINDOW") or 32768),  # not known for a local model
        stream=stream,
    )


def tool_results(messages):
    """(tool name, status, text) for each tool call in the conversation."""
    names, results = {}, []
    for message in messages:
        for block in message["content"]:
            if use := block.get("toolUse"):
                names[use["toolUseId"]] = use["name"]
            if result := block.get("toolResult"):
                text = " ".join(part.get("text", "") for part in result["content"])
                results.append((names.get(result["toolUseId"]), result["status"], text))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-stream", action="store_true", help="ask LiteLLM for one complete answer")
    args = parser.parse_args(argv)
    telemetry = send_traces()
    chunks = []
    with MCPClient(url=require_env("MCP_URL"), tool_filters={"allowed": [TOOL]}) as mcp:
        agent = Agent(
            model=build_model(not args.no_stream), system_prompt=SYSTEM, tools=mcp.list_tools_sync(),
            name="atlas-strands-recipe", callback_handler=lambda **event: chunks.append(1) if "data" in event else None,
        )
        result = agent(QUESTION)
    if telemetry is not None:
        telemetry.tracer_provider.force_flush()
    calls = tool_results(agent.messages)
    print(json.dumps({
        "answer": str(result).strip(), "stop_reason": result.stop_reason, "tool_calls": calls,
        "text_chunks": len(chunks), "stream": not args.no_stream, "traces_sent": telemetry is not None,
        "usage": dict(result.metrics.accumulated_usage),
    }, indent=2))
    return 0 if any(name == TOOL and status == "success" for name, status, _text in calls) else 1


if __name__ == "__main__":
    sys.exit(main())
