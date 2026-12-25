"""``doctor`` check for the attached host LLM server (#2298).

Read-only: one ``GET /v1/models`` from the host. It never starts or stops the
server, and no result contains the API key.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import urllib.error
import urllib.request

CHECK_ID = "local-llm-attach"
TIMEOUT_SECONDS = 3.0


def _result(status: str, message: str, **details: object) -> dict:
    return {"id": CHECK_ID, "status": status, "message": message, "details": details}


def _served_models(url: str, api_key: str) -> list[str]:
    """The model ids the server lists. Raises OSError or ValueError."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        listing = json.load(response)
    rows = listing.get("data") if isinstance(listing, dict) else None
    if not isinstance(rows, list):
        raise ValueError("no model list")
    return [str(row.get("id")) for row in rows if isinstance(row, dict)]


def _http_failure(url: str, code: int) -> dict:
    if code in (401, 403):
        return _result(
            "fail", f"{url} refused the credential (HTTP {code}). Check LOCAL_LLM_ATTACH_API_KEY.",
            http_status=code,
        )
    return _result("fail", f"{url} answered HTTP {code}.", http_status=code)


def _model_result(url: str, model: str, served: list[str]) -> dict:
    if not model:
        return _result(
            "warn", f"{url} answers, but LOCAL_LLM_ATTACH_MODEL is blank, so LiteLLM registers "
            "no model.", served_models=served,
        )
    if model not in served:
        return _result(
            "warn", f"{url} does not list LOCAL_LLM_ATTACH_MODEL={model!r}. Load the model, or use "
            "one of its listed ids.", served_models=served,
        )
    return _result("pass", f"{url} serves {model!r}.", served_models=served)


def check(env_values: Mapping[str, str]) -> dict:
    """Report whether the attached server answers and serves the chosen model."""
    def setting(name: str) -> str:
        return (env_values.get(name) or "").strip()

    if setting("LOCAL_LLM_ATTACH_SOURCE").lower() != "localhost":
        return _result("skipped", "LOCAL_LLM_ATTACH_SOURCE is not localhost.")
    url = f"http://127.0.0.1:{setting('LOCAL_LLM_ATTACH_LOCALHOST_PORT') or '1234'}/v1/models"
    try:
        served = _served_models(url, setting("LOCAL_LLM_ATTACH_API_KEY"))
    except urllib.error.HTTPError as exc:
        return _http_failure(url, exc.code)
    except OSError as exc:
        reason = getattr(exc, "reason", exc)
        return _result(
            "fail", f"No server answers at {url} ({type(reason).__name__}). Start it. On Linux it "
            "must also listen beyond loopback, or containers cannot reach it.",
        )
    except ValueError:
        return _result("fail", f"{url} did not return an OpenAI model list.")
    return _model_result(url, setting("LOCAL_LLM_ATTACH_MODEL"), served)
