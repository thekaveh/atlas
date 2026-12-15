"""A2A handoff example (#1223): owner isolation, cancellation, interruption, discovery.

The example needs the pinned ``a2a-sdk``. The module skips without it, so run it
in the scratch venv from ``examples/a2a-handoff/requirements.txt``.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("a2a")
httpx = pytest.importorskip("httpx")

ADAPTER = Path(__file__).resolve().parents[2] / "examples" / "a2a-handoff" / "adapter.py"
_spec = importlib.util.spec_from_file_location("a2a_handoff_adapter", ADAPTER)
adapter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(adapter)

A = {"Authorization": "Bearer tok-a", "A2A-Version": "1.0"}
B = {"Authorization": "Bearer tok-b", "A2A-Version": "1.0"}


def _send(text: str, message_id: str, *, return_immediately: bool = False) -> dict:
    params: dict = {"message": {"messageId": message_id, "role": "ROLE_USER", "parts": [{"text": text}]}}
    if return_immediately:
        params["configuration"] = {"return_immediately": True}
    return {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": params}


def _rpc(method: str, params: dict) -> dict:
    return {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}


def _run(coro):
    return asyncio.run(coro)


async def _until_state(client, task_id: str, state: str) -> dict:
    """Poll GetTask until the task reaches ``state``. Fails after about two seconds."""
    for _ in range(100):
        task = (await client.post("/", json=_rpc("GetTask", {"id": task_id}), headers=A)).json()["result"]
        if task["status"]["state"] == state:
            return task
        await asyncio.sleep(0.02)
    raise AssertionError(f"task {task_id} never reached {state}")


async def _client(app):
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _app():
    return adapter.build_app("http://test", tokens={"tok-a": "a", "tok-b": "b"})


def test_summary_is_the_first_three_sentences() -> None:
    assert adapter.summarize("One. Two. Three. Four.") == "One. Two. Three."
    assert adapter.summarize("Only one") == "Only one"


def test_handoff_completes_with_the_summary_artifact() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            sent = (await client.post("/", json=_send("One. Two. Three. Four.", "m1"), headers=A)).json()
            task = sent["result"]["task"]
            assert task["status"]["state"] == "TASK_STATE_COMPLETED"
            assert task["artifacts"][0]["parts"][0]["text"] == "One. Two. Three."

    _run(scenario())


def test_unauthorized_discovery_shows_only_the_public_skill() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            public = (await client.get("/.well-known/agent-card.json")).json()
            assert [skill["id"] for skill in public["skills"]] == ["summarize"]
            anonymous = (await client.post("/", json=_rpc("GetExtendedAgentCard", {}),
                                         headers={"A2A-Version": "1.0"})).json()
            assert [skill["id"] for skill in anonymous["result"]["skills"]] == ["summarize"]
            authenticated = (await client.post("/", json=_rpc("GetExtendedAgentCard", {}), headers=A)).json()
            assert "internal-audit" in [skill["id"] for skill in authenticated["result"]["skills"]]

    _run(scenario())


def test_another_owner_cannot_fetch_the_artifact() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            task_id = (await client.post("/", json=_send("A. B. C.", "m1"), headers=A)).json()["result"]["task"]["id"]
            own = (await client.post("/", json=_rpc("GetTask", {"id": task_id}), headers=A)).json()
            assert own["result"]["status"]["state"] == "TASK_STATE_COMPLETED"
            other = (await client.post("/", json=_rpc("GetTask", {"id": task_id}), headers=B)).json()
            assert other["error"]["code"] == -32001  # TaskNotFoundError

    _run(scenario())


def test_cancel_ends_a_held_task_in_canceled() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            held = (await client.post("/", json=_send("hold this", "m2", return_immediately=True),
                                      headers=A)).json()["result"]["task"]["id"]
            await _until_state(client, held, "TASK_STATE_WORKING")
            cancelled = (await client.post("/", json=_rpc("CancelTask", {"id": held}), headers=A)).json()
            assert cancelled["result"]["status"]["state"] == "TASK_STATE_CANCELED"

    _run(scenario())


def test_an_interrupted_task_ends_in_failed(monkeypatch) -> None:
    def boom(_text: str) -> str:
        raise RuntimeError("interrupted mid-work")

    monkeypatch.setattr(adapter, "summarize", boom)

    async def scenario():
        async with await _client(_app()) as client:
            failed = (await client.post("/", json=_send("A. B.", "m3"), headers=A)).json()
            assert failed["result"]["task"]["status"]["state"] == "TASK_STATE_FAILED"

    _run(scenario())


def test_a_call_without_a_valid_token_is_refused() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            anonymous = await client.post("/", json=_send("A. B.", "m4"), headers={"A2A-Version": "1.0"})
            assert anonymous.status_code == 401
            bogus = await client.post(
                "/", json=_send("A. B.", "m5"),
                headers={"Authorization": "Bearer nope", "A2A-Version": "1.0"},
            )
            assert bogus.status_code == 401

    _run(scenario())


def test_public_card_declares_bearer_auth_and_the_extended_card() -> None:
    async def scenario():
        async with await _client(_app()) as client:
            card = (await client.get("/.well-known/agent-card.json")).json()
            assert card["capabilities"]["extendedAgentCard"] is True
            assert "bearer" in card["securitySchemes"]

    _run(scenario())
