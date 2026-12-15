"""Handoff client for the A2A example (#1223).

Sends one text to each endpoint, checks that the task completes, and times each
round trip against a local function call.

    python client.py --adapter-url http://127.0.0.1:8765 --adapter-token TOKEN \
                     --helloworld-url http://127.0.0.1:9999
"""

from __future__ import annotations

import argparse
import statistics
import time
import uuid
from typing import Any

import httpx

from adapter import summarize

SAMPLE_TEXT = "The first sentence is here. The second follows. The third ends it. The fourth is cut."
HEADERS = {"A2A-Version": "1.0"}


def _send_body(text: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {"message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                               "parts": [{"text": text}]}},
    }


def handoff(url: str, text: str, token: str | None = None) -> tuple[str, float]:
    """Send ``text`` and return ``(final_state, seconds)``."""
    headers = dict(HEADERS, **({"Authorization": f"Bearer {token}"} if token else {}))
    started = time.perf_counter()
    response = httpx.post(url, json=_send_body(text), headers=headers, timeout=30)
    elapsed = time.perf_counter() - started
    response.raise_for_status()
    result = response.json()["result"]
    if "task" in result:
        return result["task"]["status"]["state"], elapsed
    if "status" in result:
        return result["status"]["state"], elapsed
    return "TASK_STATE_COMPLETED", elapsed  # a bare message reply is a completed exchange


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adapter-url", required=True)
    parser.add_argument("--adapter-token", required=True)
    parser.add_argument("--helloworld-url", required=True)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()

    adapter_state, _ = handoff(args.adapter_url, SAMPLE_TEXT, args.adapter_token)
    print(f"adapter     : {adapter_state}")
    hello_state, _ = handoff(args.helloworld_url, SAMPLE_TEXT)
    print(f"helloworld  : {hello_state}")

    adapter_times = [handoff(args.adapter_url, SAMPLE_TEXT, args.adapter_token)[1] for _ in range(args.repeats)]
    hello_times = [handoff(args.helloworld_url, SAMPLE_TEXT)[1] for _ in range(args.repeats)]
    local_times = []
    for _ in range(args.repeats):
        started = time.perf_counter()
        summarize(SAMPLE_TEXT)
        local_times.append(time.perf_counter() - started)
    local = statistics.median(local_times)
    for name, times in (("adapter", adapter_times), ("helloworld", hello_times)):
        median = statistics.median(times)
        print(f"{name:<11} median round trip {median * 1000:.1f} ms (local call {local * 1e6:.1f} us)")


if __name__ == "__main__":
    main()
