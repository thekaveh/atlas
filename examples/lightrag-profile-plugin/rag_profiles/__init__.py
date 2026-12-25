"""Serve LightRAG query-profile aliases as an OpenAI chat-completion route."""

import json
import logging
import os
import time
import uuid

from fastapi import APIRouter
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

router = APIRouter(prefix="/chat", tags=["lightrag-query-profiles"])
QUERY_KEYS = ("mode", "top_k", "chunk_top_k", "max_total_tokens", "enable_rerank")
_log = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    model: str
    messages: list[dict]
    stream: bool = False


def _error(status: int, code: str, message: str) -> JSONResponse:
    kind = "invalid_request_error" if status < 500 else "api_error"
    return JSONResponse(status_code=status, content={"error": {"message": message, "type": kind, "code": code}})


def _profile_for(alias: str) -> dict | None:
    """The profile this consumer owns for ``alias``."""
    path, owner = os.getenv("LIGHTRAG_QUERY_PROFILES_FILE", ""), os.getenv("PROFILE_PLUGIN_CONSUMER", "")
    if not owner or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as handle:
        profiles = json.load(handle).get("profiles", [])
    return next((p for p in profiles if p.get("litellm_alias") == alias and p.get("consumer") == owner), None)


def _question(messages: list[dict]) -> str:
    """The text of the last user message; chat clients send a string or text parts."""
    content = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
    if isinstance(content, list):
        content = "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content or ""


async def run_query(payload: dict) -> str:
    import httpx  # imported here so tests need no httpx

    base = os.environ["LIGHTRAG_ENDPOINT"].rstrip("/")
    headers = {"X-API-Key": os.getenv("LIGHTRAG_API_KEY", "")}
    async with httpx.AsyncClient(timeout=120) as client:
        reply = await client.post(f"{base}/query", json=payload, headers=headers)
    reply.raise_for_status()
    return str(reply.json().get("response", ""))


def _events(base: dict, answer: str):
    """The answer as server-sent events. LightRAG has already finished it."""
    for delta, finish in (({"role": "assistant", "content": answer}, None), ({}, "stop")):
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        yield f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', 'choices': [choice]})}\n\n"
    yield "data: [DONE]\n\n"


@router.post("/completions")
async def completions(body: ChatRequest):
    profile = _profile_for(body.model)
    if profile is None:
        return _error(404, "model_not_found", f"The model {body.model!r} does not exist.")
    question = _question(body.messages)
    if len(question.strip()) < 3:  # LightRAG's own minimum
        return _error(400, "invalid_request", "The question needs 3 characters or more.")
    payload = {"query": question, **{key: profile[key] for key in QUERY_KEYS if key in profile}}
    try:
        answer = await run_query(payload)
    except Exception as exc:  # noqa: BLE001 - the caller gets a fixed text
        _log.error("LightRAG query for alias %r failed: %s", body.model, type(exc).__name__)
        return _error(502, "upstream_error", "The LightRAG query failed.")
    base = {"id": f"chatcmpl-{uuid.uuid4().hex}", "created": int(time.time()), "model": body.model}
    if body.stream:
        return StreamingResponse(_events(base, answer), media_type="text/event-stream")
    message = {"role": "assistant", "content": answer}
    return {**base, "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}
