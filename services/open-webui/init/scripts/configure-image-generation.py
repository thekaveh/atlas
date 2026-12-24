#!/usr/bin/env python3
"""Seed Open WebUI's ComfyUI image workflow, node map and model on first run.

Open WebUI reads the node map from no environment variable, so its image
settings can only be completed through the API (#1372). Settings that an admin
saved are never changed.
"""

import os
import sys
import time

import psycopg2
import requests

from register_helpers import api_reachable, fetch_admin_row, make_token

# Same reason as register-functions.py: show progress in `docker logs` at once.
sys.stdout.reconfigure(line_buffering=True)

WEBUI_URL = os.environ["WEBUI_URL"]
WEBUI_SECRET_KEY = os.environ["WEBUI_SECRET_KEY"]
DATABASE_URL = os.environ["DATABASE_URL"]
ENABLED = os.environ.get("OPEN_WEB_UI_ENABLE_IMAGE_GENERATION", "false").strip().lower() == "true"
WORKFLOW_FILE = os.environ.get("IMAGE_WORKFLOW_FILE", "/workflows/default-text-to-image.json")

# The checkpoint and the node ids of WORKFLOW_FILE. Every node needs its `key`:
# Open WebUI falls back to "text", which would write a size into a text input.
MODEL = "v1-5-pruned-emaonly.safetensors"
NODES = [
    {"type": "prompt", "key": "text", "node_ids": ["6"]},
    {"type": "negative_prompt", "key": "text", "node_ids": ["7"]},
    {"type": "model", "key": "ckpt_name", "node_ids": ["4"]},
    {"type": "width", "key": "width", "node_ids": ["5"]},
    {"type": "height", "key": "height", "node_ids": ["5"]},
    {"type": "steps", "key": "steps", "node_ids": ["3"]},
    {"type": "seed", "key": "seed", "node_ids": ["3"]},
]

MAX_RETRIES = 60
RETRY_INTERVAL = 5


def _get(path, headers):
    response = requests.get(f"{WEBUI_URL}/api/v1/images/{path}", headers=headers, timeout=10)
    response.raise_for_status()
    return response.json()


def _post(path, headers, body):
    response = requests.post(
        f"{WEBUI_URL}/api/v1/images/{path}", headers=headers, json=body, timeout=10
    )
    response.raise_for_status()


def seed(headers):
    """Return True when the settings were written, False when none are needed.

    The engine check matters: Open WebUI keeps one model setting for all
    engines, so writing it would break an admin's OpenAI or Gemini setup.
    """
    config = _get("config", headers)
    if config["engine"] != "comfyui" or config["comfyui"]["COMFYUI_WORKFLOW_NODES"]:
        return False
    # The model goes first: a saved node map marks the seeding as complete, so
    # a run that fails in between is repeated at the next start.
    image = _get("image/config", headers)
    if not image["MODEL"]:
        _post("image/config/update", headers, {**image, "MODEL": MODEL})
    with open(WORKFLOW_FILE, encoding="utf-8") as workflow:
        config["comfyui"]["COMFYUI_WORKFLOW"] = workflow.read()
    config["comfyui"]["COMFYUI_WORKFLOW_NODES"] = NODES
    # The endpoint takes the whole form, so the other providers go back unchanged.
    _post("config/update", headers, config)
    return True


def wait_for_webui():
    for _ in range(MAX_RETRIES):
        if api_reachable(WEBUI_URL, "/api/v1/images/config"):
            return True
        time.sleep(RETRY_INTERVAL)
    return False


def main():
    if not ENABLED:
        print("open-webui-init: Image generation is off, skipping its setup")
        return
    if not wait_for_webui():
        print("open-webui-init: ERROR - Open WebUI not available for image setup")
        sys.exit(1)
    try:
        row = fetch_admin_row(DATABASE_URL)
        if not row:
            print("open-webui-init: ERROR - No admin user found. Cannot set up image generation.")
            sys.exit(1)
        written = seed({"Authorization": f"Bearer {make_token(row[0], WEBUI_SECRET_KEY)}"})
    except (psycopg2.Error, requests.RequestException, OSError, KeyError, ValueError) as exc:
        print(f"open-webui-init: ERROR - Image setup failed: {type(exc).__name__}: {exc}")
        sys.exit(1)
    print(
        "open-webui-init: Image workflow and model saved"
        if written
        else "open-webui-init: Image settings are already set, left unchanged"
    )


if __name__ == "__main__":
    main()
