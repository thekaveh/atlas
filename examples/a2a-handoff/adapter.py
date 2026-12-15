"""Disposable A2A handoff adapter for one bounded task (#1223).

It serves a single `summarize` skill: the first three sentences of the input,
with no model call. Auth is an HTTP bearer token, and the server denies by
default: every JSON-RPC call needs a valid token, except an unauthenticated
GetExtendedAgentCard, which returns the public card only. Each token maps to an
owner, and a task can be read only by the owner that created it. A private skill
appears only in the authenticated extended card. This is an example, not a
production service.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from typing import Any

from a2a.auth.user import UnauthenticatedUser, User
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.context import ServerCallContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    Part,
    SecurityScheme,
    Task,
    TaskState,
    TaskStatus,
)
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

TOKEN_ENV = "A2A_HANDOFF_TOKEN"
SUMMARY_SENTENCES = 3
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")


def summarize(text: str) -> str:
    """The first three sentences of ``text``, joined by single spaces."""
    sentences = [s for s in _SENTENCE_BREAK.split(text.strip()) if s]
    return " ".join(sentences[:SUMMARY_SENTENCES])


def _input_text(context: RequestContext) -> str:
    message = context.message
    if message is None:
        return ""
    return "".join(part.text for part in message.parts if part.text)


class SummarizeExecutor(AgentExecutor):
    """Runs the `summarize` skill. Any error in the work fails the task.

    Input that starts with ``hold`` parks the task in WORKING until it is
    cancelled. The example uses it to prove cancellation.
    """

    def __init__(self) -> None:
        self._holds: dict[str, asyncio.Event] = {}

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        if context.current_task is None:
            # The handler requires the Task before any status update.
            await event_queue.enqueue_event(
                Task(
                    id=context.task_id,
                    context_id=context.context_id,
                    status=TaskStatus(state=TaskState.Value("TASK_STATE_SUBMITTED")),
                ),
            )
        await updater.start_work()
        text = _input_text(context)
        if text.startswith("hold"):
            released = asyncio.Event()
            self._holds[context.task_id] = released
            try:
                await released.wait()
            finally:
                self._holds.pop(context.task_id, None)
            return
        try:
            if not text:
                raise ValueError("the message has no text to summarize")
            await updater.add_artifact([Part(text=summarize(text))], name="summary")
        except Exception:  # noqa: BLE001 - an interrupted or failed task ends FAILED
            await updater.failed()
            return
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        held = self._holds.get(context.task_id)
        if held is not None:
            held.set()
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def owner_for(token: str) -> str:
    """A stable owner name for a bearer token. The raw token is never stored."""
    return "owner-" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _public_skill() -> AgentSkill:
    return AgentSkill(
        id="summarize",
        name="Summarize",
        description="Returns the first three sentences of the input text.",
        tags=["text", "summary"],
        input_modes=["text/plain"],
        output_modes=["text/plain"],
    )


def _private_skill() -> AgentSkill:
    return AgentSkill(
        id="internal-audit",
        name="Internal audit",
        description="Private capability, listed only in the authenticated extended card.",
        tags=["private"],
        input_modes=["text/plain"],
        output_modes=["text/plain"],
    )


def build_card(base_url: str) -> AgentCard:
    return AgentCard(
        name="Atlas A2A handoff example",
        description="One bounded summarize task, with bearer-token auth.",
        version="0.1.0",
        supported_interfaces=[
            AgentInterface(url=base_url, protocol_binding="JSONRPC", protocol_version="1.0"),
        ],
        capabilities=AgentCapabilities(extended_agent_card=True),
        security_schemes={
            "bearer": SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer")),
        },
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[_public_skill()],
    )


def build_extended_card(public: AgentCard) -> AgentCard:
    extended = AgentCard()
    extended.CopyFrom(public)
    extended.skills.append(_private_skill())
    return extended


def _bearer_value(authorization: str) -> str | None:
    if not authorization.lower().startswith("bearer "):
        return None
    return authorization[len("bearer "):].strip() or None


class _AuthenticatedUser(User):
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


class _Owners:
    """Maps a presented bearer token to its owner, or to None when unknown."""

    def __init__(self, tokens: dict[str, str]) -> None:
        self._owners = {token: owner_for(token) for token in tokens}

    def owner(self, token: str | None) -> str | None:
        if token is None:
            return None
        return self._owners.get(token)


class _ContextBuilder:
    """Builds the per-request call context from the bearer token."""

    def __init__(self, owners: _Owners) -> None:
        self._owners = owners

    def build(self, request: Any) -> ServerCallContext:
        owner = self._owners.owner(_bearer_value(request.headers.get("authorization", "")))
        user: User = _AuthenticatedUser(owner) if owner is not None else UnauthenticatedUser()
        # The version validator reads the request headers from the context state.
        return ServerCallContext(user=user, state={"headers": dict(request.headers)})


def _owner_of(context: Any) -> str:
    if not context.user.is_authenticated:
        raise PermissionError("tasks belong to an authenticated caller")
    return context.user.user_name


def _token_from_scope(scope: dict[str, Any]) -> str | None:
    for name, value in scope["headers"]:
        if name.lower() == b"authorization":
            return _bearer_value(value.decode("latin-1"))
    return None


def _is_extended_card_call(body: bytes) -> bool:
    try:
        payload = json.loads(body)
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("method") == "GetExtendedAgentCard"


class _RequireBearer:
    """ASGI middleware: deny by default.

    A POST needs a valid bearer token. The one exception is an unauthenticated
    GetExtendedAgentCard, which the handler answers with the public card only.
    The agent card GET stays open. A presented but unknown token is refused
    even for that exception.
    """

    def __init__(self, app: Any, owners: _Owners) -> None:
        self.app = app
        self.owners = owners

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = b""
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        token = _token_from_scope(scope)
        if self.owners.owner(token) is None:
            public_extended = token is None and _is_extended_card_call(body)
            if not public_extended:
                response = JSONResponse(
                    {"error": "missing or invalid bearer token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        replayed = False

        async def replay() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def build_app(base_url: str, tokens: dict[str, str] | None = None) -> Starlette:
    """The A2A app. ``tokens`` maps each accepted bearer token to a label."""
    accepted = tokens if tokens is not None else {os.environ[TOKEN_ENV]: "default"}
    owners = _Owners(accepted)
    public_card = build_card(base_url)
    extended_card = build_extended_card(public_card)

    async def extended_card_for(card: AgentCard, context: Any) -> AgentCard:
        """Only an authenticated caller sees the private skill."""
        if not context.user.is_authenticated:
            fallback = AgentCard()
            fallback.CopyFrom(public_card)
            return fallback
        return card

    store = InMemoryTaskStore(owner_resolver=_owner_of)
    handler = DefaultRequestHandlerV2(
        agent_executor=SummarizeExecutor(),
        task_store=store,
        agent_card=public_card,
        extended_agent_card=extended_card,
        extended_card_modifier=extended_card_for,
    )
    routes = create_agent_card_routes(public_card) + create_jsonrpc_routes(
        handler, rpc_url="/", context_builder=_ContextBuilder(owners),
    )
    return Starlette(routes=routes, middleware=[Middleware(_RequireBearer, owners=owners)])


def main() -> None:
    """Serve the adapter. The bearer token comes from ``A2A_HANDOFF_TOKEN``."""
    import uvicorn

    host = os.environ.get("A2A_HANDOFF_HOST", "127.0.0.1")
    port = int(os.environ.get("A2A_HANDOFF_PORT", "8765"))
    base_url = f"http://{host}:{port}"
    uvicorn.run(build_app(base_url), host=host, port=port)


if __name__ == "__main__":
    main()
